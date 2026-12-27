"""Unit and API tests for NEPSE Latest Dividends, Neon persistence, cooldown, and cron auth."""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import time
import pytest
from fastapi.testclient import TestClient

import api.cache as cache_mod
import api.index as index_mod
from api.dividends import (
    DividendService,
    DividendStore,
    NepseDividendFetcher,
    calculate_last_trading_day,
    merge_announcements,
    parse_agm_notice,
    parse_and_validate_book_close,
    parse_company_news_item,
    parse_corporate_action,
    parse_disclosure_item,
    parse_dividend_notice,
    resolve_book_close_from_news,
)

client = TestClient(index_mod.app)


def test_parse_disclosure_items_and_skip_non_dividends():
    company_map = {"GVL": "Green Ventures Limited", "BPCL": "Butwal Power Company Limited"}

    agm_item = {
        "newsHeadline": "GVL AGM Notice 82-83 [GVL] ",
        "newsBody": (
            "Annual General Meeting of GVL\nFiscal Year: 2082-2083\n"
            "Book Close Date: 12/15/2026\nCash Dividend: 1.0526%\nBonus Shares: 20%"
        ),
        "addedDate": "2026-12-08T10:24:21.687",
    }
    parsed_gvl = parse_disclosure_item(agm_item, company_map)
    assert parsed_gvl is not None
    assert parsed_gvl["symbol"] == "GVL"
    assert parsed_gvl["fiscal_year"] == "2082-2083"
    assert parsed_gvl["bonus_percent"] == 20.0
    assert parsed_gvl["cash_percent"] == 1.0526
    assert parsed_gvl["book_close_date"] == "2026-12-15"
    assert parsed_gvl["announcement_date"] == "2026-12-08"
    assert parsed_gvl["status_label"] == "AGM Notice"

    bc_html_item = {
        "newsHeadline": "BPCL's Book Closure Date [BPCL] ",
        "newsBody": "<p>Book Close of BPCL\nBook Close Date : 12/21/2026\nCash Dividend: 9%</p>",
        "addedDate": "2026-12-07T15:47:35.687",
    }
    parsed_bpcl = parse_disclosure_item(bc_html_item, company_map)
    assert parsed_bpcl is not None
    assert parsed_bpcl["book_close_date"] == "2026-12-21"
    assert parsed_bpcl["cash_percent"] == 9.0

    ceo_item = {
        "newsHeadline": "CEO appointment [SMJC] ",
        "newsBody": "<p>CEO appointment</p>",
        "addedDate": "2026-12-08T16:01:10.763",
    }
    assert parse_disclosure_item(ceo_item, company_map) is None

    precision_item = {
        "newsHeadline": "GVL Dividend Notice [GVL]",
        "newsBody": "Bonus Shares: 12.125%\nCash Dividend: 0.63815789%",
        "addedDate": "2026-12-08T10:00:00",
    }
    parsed_precision = parse_disclosure_item(precision_item, company_map)
    assert parsed_precision is not None
    assert parsed_precision["bonus_percent"] == 12.125
    assert parsed_precision["cash_percent"] == 0.63815789


def test_parse_dividend_agm_and_corporate_action_statuses():
    div = parse_dividend_notice(
        "NABIL",
        "Nabil Bank Limited",
        {
            "companyNews": {
                "newsHeadline": "Declaration of Dividend [NABIL]",
                "addedDate": "2026-09-06T14:02:26.493",
                "dividendsNotice": {
                    "cashDividend": 10.8,
                    "bonusShare": 5.0,
                    "rightShare": 0.0,
                    "financialYear": {"fyNameNepali": "2082-2083"},
                },
            }
        },
    )
    assert div is not None
    assert div["status_label"] == "Proposed"

    agm = parse_agm_notice(
        "NABIL",
        "Nabil Bank Limited",
        {
            "companyNews": {
                "newsHeadline": "42nd AGM [NABIL]",
                "newsBody": "Fiscal Year: 2082-2083",
                "addedDate": "2026-09-17T10:00:00",
                "agmNotice": {
                    "bookCloseDate": "2026-09-30",
                    "cashDividend": 10.8,
                    "bonusShare": 5.0,
                },
            }
        },
    )
    assert agm is not None
    assert agm["book_close_date"] == "2026-09-30"
    assert agm["status_label"] == "AGM Notice"

    ca = parse_corporate_action(
        "NICA",
        "NIC Asia Bank",
        {
            "activeStatus": "RIGHTS_APPROVED",
            "submittedDate": "2026-11-26T15:56:11",
            "fiscalYear": "2082-2083",
            "rightPercentage": 50.0,
        },
        ltp_map={"NICA": 247.0},
    )
    assert ca is not None
    assert ca["right_percent"] == 50.0
    assert ca["status_label"] == "Approved"
    assert ca["ltp"] == 247.0


def test_smart_bs_dates_book_close_validation_and_last_trading_day():
    # BS 2083-08-28 -> AD 2026-12-14
    assert parse_and_validate_book_close("2083-08-28", "2026-12-06") == "2026-12-14"
    assert parse_and_validate_book_close("8/28/2083", "2026-12-06") == "2026-12-14"
    # Reject historical book close older than announcement date
    assert parse_and_validate_book_close("2025-12-01", "2026-12-06") is None

    # 2026-12-13 is Sunday -> Saturday (12) & Sunday (13) closed -> Friday 2026-12-11
    assert calculate_last_trading_day("2026-12-13", holidays=set()) == "2026-12-11"
    # If Friday (2026-12-11) is also a NEPSE holiday, last trading day skips back to Thursday 2026-12-10
    assert calculate_last_trading_day("2026-12-13", holidays={"2026-12-11"}) == "2026-12-10"
    # Consecutive holidays + Sat/Sun: 2026-12-28 (Mon) skips 27 (Sun), 26 (Sat), 25 (Christmas), 24 (Udhauli) -> 2026-12-23 (Wed)
    assert (
        calculate_last_trading_day("2026-12-28", holidays={"2026-12-24", "2026-12-25"})
        == "2026-12-23"
    )
    # 2026-12-15 is Tuesday -> previous day 2026-12-14 is Monday (trading day)
    assert calculate_last_trading_day("2026-12-15", holidays=set()) == "2026-12-14"


def test_unl_per_share_and_company_news_right_book_close():
    unl = parse_dividend_notice(
        "UNL",
        "Unilever Nepal Limited",
        {
            "companyNews": {
                "newsHeadline": "Dividend Declaration of UNL (1540 per equity share) [UNL]",
                "newsBody": "Dividend Declaration of UNL\nFiscal Year: 2082-2083",
                "addedDate": "2026-11-02T09:01:04.97",
                "dividendsNotice": {
                    "cashDividend": 0.0,
                    "bonusShare": 0.0,
                    "rightShare": 0.0,
                    "financialYear": {"fyNameNepali": "2082-2083"},
                },
            }
        },
    )
    assert unl is not None
    assert unl["cash_percent"] == 1540.0
    assert unl["cash_is_per_share"] is True
    assert unl["announcement_time"] == "09:01"

    nica_bc = parse_company_news_item(
        "NICA",
        "NIC Asia Bank Ltd.",
        {
            "companyNews": {
                "newsHeadline": "Book Closure for 50% right issue [NICA]",
                "newsBody": "",
                "addedDate": "2026-11-18T16:23:55.867",
                "bookCloseNotice": {
                    "rightBookCloseDate": "2026-11-27",
                    "rightShare": 50.0,
                },
            }
        },
        ltp_map={"NICA": 247.0},
    )
    assert nica_bc is not None
    assert nica_bc["right_percent"] == 50.0
    assert nica_bc["book_close_date"] == "2026-11-27"
    assert nica_bc["last_trading_day"] == "2026-11-26"
    assert nica_bc["ltp"] == 247.0


def test_resolve_book_close_from_news_text_only_and_rejects_stale_news():
    records = [
        {
            "symbol": "SHL",
            "company_name": "Soaltee Hotel",
            "fiscal_year": "2082-2083",
            "bonus_percent": 15.0,
            "cash_percent": 16.5789,
            "right_percent": 0.0,
            "book_close_date": None,
            "last_trading_day": None,
            "announcement_date": "2026-11-20",
        }
    ]
    news = [
        # Stale previous-year notice (> 5 days before 2026-11-20) -> MUST be ignored
        {
            "companyNews": {
                "newsHeadline": "Book Closure Notice [SHL]",
                "newsBody": "Book close on 2025-12-10",
                "addedDate": "2025-11-25T10:00:00",
                "bookCloseNotice": {"rightBookCloseDate": "2025-12-10"},
            }
        },
        # Current-cycle text-only notice (no percentages repeated, no structured bookCloseNotice)
        {
            "companyNews": {
                "newsHeadline": "Book Closure Date for 52nd AGM [SHL]",
                "newsBody": "Book Close will remain closed on 2026-12-18 for upcoming AGM.",
                "addedDate": "2026-11-28T14:00:00",
                "bookCloseNotice": None,
                "agmNotice": None,
            }
        },
    ]

    resolve_book_close_from_news(records, news)
    assert records[0]["book_close_date"] == "2026-12-18"
    assert records[0]["last_trading_day"] == "2026-12-17"


def test_headline_fy_extraction_variants():
    parsed = parse_disclosure_item(
        {
            "newsHeadline": "GVL AGM Notice 82-83 [GVL]",
            "newsBody": "Bonus Shares: 20%\nCash Dividend: 1.0526%",
            "addedDate": "2026-12-08T10:24:21",
        },
        {"GVL": "Green Ventures Limited"},
    )
    assert parsed is not None
    assert parsed["fiscal_year"] == "2082-2083"


def test_merge_deduplicates_book_close_and_fiscal_year_and_sorts_newest():
    existing = [
        {
            "symbol": "HDL",
            "company_name": "Himalayan Distillery",
            "fiscal_year": "2082-2083",
            "bonus_percent": 20.0,
            "cash_percent": 5.0,
            "right_percent": 0.0,
            "book_close_date": None,
            "announcement_date": "2026-12-04",
            "status": "proposed",
            "status_label": "Proposed",
            "source_kind": "disclosure",
        }
    ]
    incoming = [
        {
            "symbol": "HDL",
            "company_name": "Himalayan Distillery",
            "fiscal_year": None,
            "bonus_percent": 20.0,
            "cash_percent": 5.0,
            "right_percent": 0.0,
            "book_close_date": "2027-01-05",
            "announcement_date": "2026-12-04",
            "status": "proposed",
            "status_label": "Proposed",
            "source_kind": "disclosure",
        },
        {
            "symbol": "GVL",
            "company_name": "Green Ventures",
            "fiscal_year": "2082-2083",
            "bonus_percent": 20.0,
            "cash_percent": 1.0526,
            "right_percent": 0.0,
            "book_close_date": "2026-12-15",
            "announcement_date": "2026-12-08",
            "status": "agm_notice",
            "status_label": "AGM Notice",
            "source_kind": "disclosure",
        },
    ]

    merged = merge_announcements(existing, incoming)
    assert len(merged) == 2
    assert merged[0]["symbol"] == "GVL"
    assert merged[1]["symbol"] == "HDL"
    assert merged[1]["book_close_date"] == "2027-01-05"
    assert merged[1]["fiscal_year"] == "2082-2083"


class FakeFetcher:
    def __init__(self, should_fail: bool = False) -> None:
        self.calls = 0
        self.should_fail = should_fail

    async def fetch_disclosures(self):
        self.calls += 1
        if self.should_fail:
            raise RuntimeError("NEPSE unreachable")
        return (
            [
                {
                    "symbol": "TESTCO",
                    "company_name": "Test Hydro Ltd",
                    "fiscal_year": "2082-2083",
                    "bonus_percent": 12.0,
                    "cash_percent": 3.0,
                    "cash_is_per_share": False,
                    "right_percent": 0.0,
                    "book_close_date": "2026-12-20",
                    "last_trading_day": "2026-12-17",
                    "announcement_date": "2026-12-09",
                    "announcement_time": "10:15",
                    "ltp": 550.0,
                    "status": "proposed",
                    "status_label": "Proposed",
                    "source_kind": "disclosure",
                    "is_live": False,
                }
            ],
            {},
            {},
            ["TESTCO"],
            {},
            {"TESTCO": 550.0},
            [],
            255,
        )

    async def fetch_symbol(self, symbol: str):
        items, ltp_map, _ = await self.fetch_symbol_with_profile(symbol)
        return items, ltp_map

    async def fetch_symbol_with_profile(self, symbol: str):
        self.calls += 1
        if self.should_fail:
            raise RuntimeError("NEPSE unreachable")
        sym = symbol.upper()
        return (
            [
                {
                    "symbol": sym,
                    "company_name": f"{sym} Company",
                    "fiscal_year": "2082-2083",
                    "bonus_percent": 15.0,
                    "cash_percent": 5.0,
                    "cash_is_per_share": False,
                    "right_percent": 0.0,
                    "book_close_date": "2026-12-28",
                    "last_trading_day": "2026-12-27",
                    "announcement_date": "2026-12-09",
                    "announcement_time": "11:00",
                    "ltp": 620.0,
                    "status": "agm_notice",
                    "status_label": "AGM Notice",
                    "source_kind": "agm",
                    "is_live": False,
                }
            ],
            {sym: 620.0},
            {
                "symbol": sym,
                "name": f"{sym} Company",
                "nepse_security_id": 147,
                "nepse_company_id": 17,
                "face_value": "10.00" if sym == "SHL" else "100.00",
                "listed_shares": "117515254",
                "paid_up_capital": "1175152540",
                "isin": "NPE168A00002",
                "listing_date": "1993-02-07",
            },
        )

    async def fetch_batch(self, cursor: int = 0, batch_size: int = 25):
        self.calls += 1
        if self.should_fail:
            raise RuntimeError("NEPSE timeout")
        items, *_, ltp_map, raw_disclosures, _payload_id = await self.fetch_disclosures()
        return {
            "items": items,
            "company_profiles": [],
            "raw_disclosures": raw_disclosures,
            "ltp_map": ltp_map,
            "next_cursor": 1,
            "total_companies": 281,
            "errors": 0,
        }


@pytest.fixture
def isolated_dividend_service(monkeypatch):
    state = {
        "snapshot": {
            "last_updated": "2026-12-08T04:15:00+00:00",
            "batch_cursor": 0,
            "total_companies": 281,
            "source": "neon",
            "items": [
                {
                    "symbol": "OLDCO",
                    "company_name": "Old Company",
                    "fiscal_year": "2082-2083",
                    "bonus_percent": 5.0,
                    "cash_percent": 5.0,
                    "right_percent": 0.0,
                    "book_close_date": "2026-12-10",
                    "announcement_date": "2026-12-01",
                    "status": "proposed",
                    "status_label": "Proposed",
                    "source_kind": "disclosure",
                }
            ],
        },
        "reload_at": None,
        "save_calls": [],
    }

    monkeypatch.setenv("DATABASE_URL", "postgresql://test:test@localhost/test")
    for env_key in (
        "UPSTASH_REDIS_REST_URL",
        "UPSTASH_REDIS_REST_TOKEN",
        "KV_REST_API_URL",
        "KV_REST_API_TOKEN",
        "VERCEL_TOKEN",
        "VERCEL_PROJECT_ID",
        "VERCEL_PROJECT_NAME",
    ):
        monkeypatch.delenv(env_key, raising=False)
    monkeypatch.setattr(
        "api.dividends.load_dividend_snapshot",
        lambda: copy.deepcopy(state["snapshot"]),
    )

    def fake_save(snapshot, *, update_cursor: bool = True):
        state["save_calls"].append({"update_cursor": update_cursor})
        prev_cursor = state["snapshot"].get("batch_cursor", 0)
        prev_total = state["snapshot"].get("total_companies", 0)
        saved = copy.deepcopy(snapshot)
        if not update_cursor:
            saved["batch_cursor"] = prev_cursor
            saved["total_companies"] = prev_total
        state["snapshot"] = saved
        return {
            "last_updated": saved["last_updated"],
            "batch_cursor": saved.get("batch_cursor", 0),
            "total_companies": saved.get("total_companies", 0),
            "items_saved": len(saved.get("items", [])),
            "source": "neon",
        }

    def fake_cooldown(seconds):
        if state["reload_at"] is None:
            return 0
        return max(0, int(state["reload_at"] + seconds - time.monotonic()))

    def fake_reserve(seconds):
        remaining = fake_cooldown(seconds)
        if remaining:
            return remaining
        state["reload_at"] = time.monotonic()
        return 0

    monkeypatch.setattr("api.dividends.save_dividend_snapshot", fake_save)
    monkeypatch.setattr("api.dividends.get_reload_cooldown_remaining", fake_cooldown)
    monkeypatch.setattr("api.dividends.reserve_reload_slot", fake_reserve)

    fake_fetcher = FakeFetcher()
    service = DividendService(
        store=DividendStore(cache_ttl_seconds=0),
        fetcher=fake_fetcher,
        cooldown_seconds=180,
    )
    monkeypatch.setattr(index_mod, "dividend_service", service)
    return service, fake_fetcher, state


def test_get_dividends_never_calls_nepse(isolated_dividend_service):
    service, fetcher, _ = isolated_dividend_service
    res = client.get("/api/dividends")
    assert res.status_code == 200
    data = res.json()
    assert fetcher.calls == 0
    assert data["last_updated"] == "2026-12-08T04:15:00+00:00"
    assert data["items"][0]["symbol"] == "OLDCO"


def test_reload_enforces_cooldown_and_saves_merged_records(isolated_dividend_service):
    service, fetcher, state = isolated_dividend_service

    # First live reload succeeds and persists merged records to Neon.
    res = client.post("/api/dividends/reload", json={})
    assert res.status_code == 200
    body = res.json()
    assert fetcher.calls == 1
    assert body["reloaded_at"] is not None
    assert body["saved"] is True
    assert body["items"][0]["symbol"] == "TESTCO"
    assert body["items"][0]["is_live"] is True

    # Neon rows must omit the transient is_live response marker.
    saved_after = state["snapshot"]
    assert saved_after["items"][0]["symbol"] == "TESTCO"
    assert "is_live" not in saved_after["items"][0]
    assert any(item["symbol"] == "OLDCO" for item in saved_after["items"])

    # Subsequent GET /api/dividends returns persisted TESTCO without calling NEPSE
    after_get = client.get("/api/dividends").json()
    assert "source" not in after_get
    assert all("source_kind" not in item for item in after_get["items"])
    assert after_get["items"][0]["symbol"] == "TESTCO"
    assert fetcher.calls == 1

    # Immediate second reload hits 429 cooldown without calling NEPSE
    second = client.post("/api/dividends/reload", json={})
    assert second.status_code == 429
    assert second.json()["cooldown_remaining_seconds"] > 0
    assert fetcher.calls == 1


def test_reload_single_symbol_and_invalid_symbol_check(isolated_dividend_service):
    service, fetcher, state = isolated_dividend_service

    bad = client.post("/api/dividends/reload", json={"symbol": "BAD SYMBOL!"})
    assert bad.status_code == 404
    assert fetcher.calls == 0
    assert state["reload_at"] is None

    ok = client.post("/api/dividends/reload", json={"symbol": "SHL"})
    assert ok.status_code == 200
    data = ok.json()
    assert data["reloaded_symbol"] == "SHL"
    assert data["items"][0]["symbol"] == "SHL"
    assert data["items"][0]["face_value"] == 10.0
    assert state["snapshot"]["company_profiles"][0]["face_value"] == "10.00"


def test_reload_failure_keeps_saved_list_intact(isolated_dividend_service):
    _, fetcher, _ = isolated_dividend_service
    fetcher.should_fail = True

    res = client.post("/api/dividends/reload", json={})
    assert res.status_code == 502
    assert "current list is unchanged" in res.json()["message"]

    saved = client.get("/api/dividends").json()
    assert saved["items"][0]["symbol"] == "OLDCO"


def test_frontend_page_routes_serve_html_and_keep_api():
    for path in (
        "/home",
        "/announcements",
        "/dividends",
        "/latest-dividends",
        "/company/NABIL",
        "/calculator",
        "/calculator/adjustment",
        "/calculator/dividend",
        "/calculator/averaging",
        "/buysell",
        "/adjustment",
        "/dividend",
        "/averaging",
    ):
        res = client.get(path, follow_redirects=False)
        assert res.status_code == 200
        assert "text/html" in res.headers["content-type"]
        assert "NEPSE Toolkit" in res.text

    # API routes remain strictly JSON API endpoints
    api_res = client.get("/api/health")
    assert api_res.status_code == 200
    assert api_res.json()["status"] == "ok"


def test_cron_requires_secret_and_preserves_list_on_failure(isolated_dividend_service, monkeypatch):
    _, fetcher, state = isolated_dividend_service

    # A missing or incorrect CRON_SECRET uses the same public response.
    monkeypatch.delenv("CRON_SECRET", raising=False)
    missing_secret = client.post("/api/dividends/cron")
    assert missing_secret.status_code == 401

    # Wrong or missing Authorization returns 401
    monkeypatch.setenv("CRON_SECRET", "super-secret-token-123")
    missing_authorization = client.post("/api/dividends/cron")
    assert missing_authorization.status_code == 401
    assert missing_authorization.json() == missing_secret.json()
    assert (
        client.get("/api/dividends/cron", headers={"Authorization": "Bearer wrong"}).status_code
        == 401
    )

    # Failed NEPSE update preserves saved list
    fetcher.should_fail = True
    failed = client.post(
        "/api/dividends/cron",
        headers={"Authorization": "Bearer super-secret-token-123"},
    )
    assert failed.status_code == 502
    assert "Neon" not in failed.json()["message"]
    assert "Traceback" not in failed.json()["message"]
    assert client.get("/api/dividends").json()["items"][0]["symbol"] == "OLDCO"

    # Successful cron update writes new data
    fetcher.should_fail = False
    ok = client.post(
        "/api/dividends/cron",
        headers={"Authorization": "Bearer super-secret-token-123"},
    )
    assert ok.status_code == 200
    assert ok.json()["status"] == "updated"
    saved_after = state["snapshot"]
    assert saved_after["items"][0]["symbol"] == "TESTCO"
    assert state["save_calls"][-1]["update_cursor"] is True


def test_missing_database_url_returns_503_across_endpoints(isolated_dividend_service, monkeypatch):
    _, fetcher, _ = isolated_dividend_service
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("POSTGRES_URL", raising=False)
    monkeypatch.setenv("CRON_SECRET", "super-secret-token-123")

    get_res = client.get("/api/dividends")
    assert get_res.status_code == 503
    assert "DATABASE_URL" not in get_res.json()["message"]
    assert "Neon" not in get_res.json()["message"]

    reload_res = client.post("/api/dividends/reload", json={})
    assert reload_res.status_code == 503
    assert "DATABASE_URL" not in reload_res.json()["message"]
    assert "Neon" not in reload_res.json()["message"]

    cron_res = client.post(
        "/api/dividends/cron",
        headers={"Authorization": "Bearer super-secret-token-123"},
    )
    assert cron_res.status_code == 503
    assert cron_res.json()["status"] == "failed"
    assert fetcher.calls == 0


def test_get_dividends_empty_store_returns_provider_neutral_response(
    isolated_dividend_service, monkeypatch
):
    monkeypatch.setattr("api.dividends.load_dividend_snapshot", lambda: None)
    res = client.get("/api/dividends")
    assert res.status_code == 200
    data = res.json()
    assert "source" not in data
    assert data["last_updated"] is None
    assert data["items"] == []


def test_reload_and_cron_bypass_stale_cache_and_preserve_cursor(isolated_dividend_service, monkeypatch):
    _, fetcher, state = isolated_dividend_service
    cached_store = DividendStore(cache_ttl_seconds=60)
    service = DividendService(
        store=cached_store,
        fetcher=fetcher,
        cooldown_seconds=180,
    )
    monkeypatch.setattr(index_mod, "dividend_service", service)

    # Warm the 60s in-memory cache with batch_cursor=0
    assert client.get("/api/dividends").status_code == 200

    # Simulate another container advancing Neon sync_state to batch_cursor=75
    state["snapshot"]["batch_cursor"] = 75
    state["snapshot"]["total_companies"] = 281

    # Reload must bypass stale cache and keep batch_cursor=75 intact
    reload_res = client.post("/api/dividends/reload", json={})
    assert reload_res.status_code == 200
    assert reload_res.json()["total_companies"] == 281
    assert state["save_calls"][-1]["update_cursor"] is False
    assert state["snapshot"]["batch_cursor"] == 75

    # Cron must also bypass stale cache (reading cursor=75 instead of cached 0)
    seen_cursors = []
    orig_fetch_batch = fetcher.fetch_batch

    async def spy_fetch_batch(cursor: int = 0, batch_size: int = 25):
        seen_cursors.append(cursor)
        return await orig_fetch_batch(cursor=cursor, batch_size=batch_size)

    monkeypatch.setattr(fetcher, "fetch_batch", spy_fetch_batch)
    monkeypatch.setenv("CRON_SECRET", "super-secret-token-123")
    cron_res = client.post(
        "/api/dividends/cron",
        headers={"Authorization": "Bearer super-secret-token-123"},
    )
    assert cron_res.status_code == 200
    assert seen_cursors == [75]
    assert state["save_calls"][-1]["update_cursor"] is True


def test_merge_absorbs_orphan_right_only_record_when_combined_arrives():
    existing = [
        {
            "symbol": "NABIL",
            "company_name": "Nabil Bank Limited",
            "fiscal_year": "2082-2083",
            "bonus_percent": 0.0,
            "cash_percent": 0.0,
            "right_percent": 50.0,
            "book_close_date": "2026-12-20",
            "announcement_date": "2026-12-01",
            "status": "agm_notice",
            "status_label": "AGM Notice",
            "source_kind": "agm",
        }
    ]
    incoming = [
        {
            "symbol": "NABIL",
            "company_name": "Nabil Bank Limited",
            "fiscal_year": "2082-2083",
            "bonus_percent": 10.0,
            "cash_percent": 5.0,
            "right_percent": 50.0,
            "book_close_date": None,
            "announcement_date": "2026-12-05",
            "status": "proposed",
            "status_label": "Proposed",
            "source_kind": "disclosure",
        }
    ]
    merged = merge_announcements(existing, incoming)
    assert len(merged) == 1
    assert merged[0]["bonus_percent"] == 10.0
    assert merged[0]["cash_percent"] == 5.0
    assert merged[0]["right_percent"] == 50.0
    assert merged[0]["book_close_date"] == "2026-12-20"
    assert merged[0]["status"] == "agm_notice"


@pytest.mark.anyio
async def test_fetch_company_profile_prefers_face_value_then_fallback(monkeypatch):
    fetcher = NepseDividendFetcher()
    payloads = {
        # Explicit security.faceValue wins even when paidUpCapital / stockListedShares is 10
        8032: {
            "stockListedShares": 8000000.0,
            "paidUpCapital": 80000000.0,
            "security": {
                "faceValue": 100.0,
                "isin": "NPE392A00008",
                "listingDate": "2022-01-16",
                "companyId": {"id": 1645, "companyName": "Buddha Bhumi Nepal Hydropower Company Limited"},
            },
        },
        # Fallback to paidUpCapital / stockListedShares when security.faceValue is missing
        9213: {
            "stockListedShares": 31711680.0,
            "paidUpCapital": 1585584000.0,
            "security": {
                "faceValue": None,
                "isin": "NPE461A00001",
                "listingDate": "2023-10-10",
                "companyId": {"id": 2845, "companyName": "HATHWAY INVESTMENT NEPAL LIMITED"},
            },
        },
        # Missing shares/capital does not drop explicit security.faceValue or metadata
        147: {
            "stockListedShares": 0,
            "paidUpCapital": None,
            "security": {
                "faceValue": 10.0,
                "isin": "NPE168A00002",
                "listingDate": "1993-02-07",
                "companyId": {"id": 17, "companyName": "Soaltee Hotel Limited"},
            },
        },
    }

    async def fake_post_json(_session, url, payload):
        assert payload == {"id": 255}
        sec_id = int(url.rsplit("/", 1)[1])
        return payloads[sec_id]

    monkeypatch.setattr(fetcher, "_post_json", fake_post_json)

    bnhc = await fetcher._fetch_company_profile(None, "BNHC", 8032, 255, "BNHC")
    assert bnhc is not None
    assert bnhc["face_value"] == "100.00"

    hathy = await fetcher._fetch_company_profile(None, "HATHY", 9213, 255, "HATHY")
    assert hathy is not None
    assert hathy["face_value"] == "50.00"

    shl = await fetcher._fetch_company_profile(None, "SHL", 147, 255, "SHL")
    assert shl is not None
    assert shl["face_value"] == "10.00"
    assert shl["listed_shares"] is None
    assert shl["paid_up_capital"] is None
    assert shl["isin"] == "NPE168A00002"


@pytest.mark.anyio
async def test_fetch_batch_counts_profile_post_errors_without_aborting(monkeypatch):
    fetcher = NepseDividendFetcher()

    async def fake_fetch_disclosures():
        return (
            [],
            {"SHL": "Soaltee Hotel Limited", "BNHC": "Buddha Bhumi"},
            {"SHL": 147, "BNHC": 8032},
            ["BNHC", "SHL"],
            {},
            {"SHL": 510.0},
            [],
            255,
        )

    async def fake_records(_session, symbol, _sec_id, company_name, _ltp_map=None):
        return [
            {
                "symbol": symbol,
                "company_name": company_name,
                "fiscal_year": "2082-2083",
                "bonus_percent": 10.0,
                "cash_percent": 5.0,
                "right_percent": 0.0,
                "status": "proposed",
                "status_label": "Proposed",
                "source_kind": "dividend",
            }
        ]

    async def fake_profile(_session, symbol, sec_id, _payload_id, company_name):
        if symbol == "BNHC":
            raise RuntimeError("RemoteDisconnected")
        return {
            "symbol": symbol,
            "name": company_name,
            "nepse_security_id": sec_id,
            "nepse_company_id": 17,
            "face_value": "10.00",
            "listed_shares": "117515254",
            "paid_up_capital": "1175152540",
            "isin": "NPE168A00002",
            "listing_date": "1993-02-07",
        }

    monkeypatch.setattr(fetcher, "fetch_disclosures", fake_fetch_disclosures)
    monkeypatch.setattr(fetcher, "_fetch_company_records", fake_records)
    monkeypatch.setattr(fetcher, "_fetch_company_profile", fake_profile)

    result = await fetcher.fetch_batch(cursor=0, batch_size=2)
    assert result["errors"] == 1
    assert len(result["items"]) == 2
    assert len(result["company_profiles"]) == 1
    assert result["company_profiles"][0]["symbol"] == "SHL"


def test_zero_percent_dividend_declarations_parsed_and_plain_agms_skipped():
    company_map = {
        "NMBMF": "NMB Microfinance Bittiya Sanstha Ltd.",
        "BUNGAL": "Bungal Hydro Limited",
        "MPFL": "Manjushree Finance Limited",
    }

    # Explicit 0% bonus + 0% cash declaration (e.g. NMBMF) is kept
    zero_disc = parse_disclosure_item(
        {
            "newsHeadline": "NMBMF Notice [NMBMF] ",
            "newsBody": "Dividend Declaration of NMBMF\nFiscal Year: 2082-2083",
            "addedDate": "2026-12-10T08:52:40.747",
        },
        company_map,
    )
    assert zero_disc is not None
    assert zero_disc["symbol"] == "NMBMF"
    assert zero_disc["fiscal_year"] == "2082-2083"
    assert zero_disc["bonus_percent"] == 0.0
    assert zero_disc["cash_percent"] == 0.0
    assert zero_disc["right_percent"] == 0.0

    zero_dn = parse_dividend_notice(
        "NMBMF",
        company_map["NMBMF"],
        {
            "companyNews": {
                "newsHeadline": "NMBMF Notice [NMBMF]",
                "newsBody": "Dividend Declaration of NMBMF\nFiscal Year: 2082-2083",
                "addedDate": "2026-12-10T08:52:40.747",
                "dividendsNotice": {
                    "cashDividend": 0.0,
                    "bonusShare": 0.0,
                    "rightShare": 0.0,
                    "financialYear": {"fyNameNepali": "2082-2083"},
                },
            }
        },
    )
    assert zero_dn is not None
    assert zero_dn["bonus_percent"] == 0.0
    assert zero_dn["cash_percent"] == 0.0

    # Plain AGM without dividend rates stays ignored in both disclosure and agm parsers
    plain_agm_disc = parse_disclosure_item(
        {
            "newsHeadline": "AGM Notice [BUNGAL]",
            "newsBody": "Annual General Meeting of BUNGAL\nFiscal Year: 2082-2083\nBook Close Date: 12/29/2026",
            "addedDate": "2026-12-10T09:00:00",
        },
        company_map,
    )
    assert plain_agm_disc is None

    plain_agm_notice = parse_agm_notice(
        "NMBMF",
        company_map["NMBMF"],
        {
            "companyNews": {
                "newsHeadline": "13th AGM [NMBMF]",
                "newsBody": "Annual General Meeting of NMBMF\nFiscal Year: 2081-2082",
                "addedDate": "2026-03-20T10:00:00",
                "agmNotice": {
                    "bookCloseDate": "2026-03-31",
                    "cashDividend": 0.0,
                    "bonusShare": 0.0,
                },
            }
        },
    )
    assert plain_agm_notice is None

    # Unclaimed dividend notices are not treated as 0% declarations
    unclaimed = parse_disclosure_item(
        {
            "newsHeadline": "Notice on Unclaimed Dividend [MPFL]",
            "newsBody": "Notice regarding unclaimed cash dividend collection.",
            "addedDate": "2026-12-10T10:00:00",
        },
        company_map,
    )
    assert unclaimed is None

    # Merging 0/0 dividend with a right issue in same FY keeps both distinct
    merged = merge_announcements(
        [zero_disc],
        [
            {
                "symbol": "NMBMF",
                "company_name": company_map["NMBMF"],
                "fiscal_year": "2082-2083",
                "bonus_percent": 0.0,
                "cash_percent": 0.0,
                "right_percent": 50.0,
                "announcement_date": "2026-12-10",
                "status": "proposed",
                "status_label": "Proposed",
                "source_kind": "disclosure",
            }
        ],
    )
    assert len(merged) == 2


def test_reload_check_updates_saves_zero_percent_dividend(isolated_dividend_service, monkeypatch):
    _, fetcher, state = isolated_dividend_service

    async def zero_disclosures():
        fetcher.calls += 1
        return (
            [
                {
                    "symbol": "NMBMF",
                    "company_name": "NMB Microfinance Bittiya Sanstha Ltd.",
                    "fiscal_year": "2082-2083",
                    "bonus_percent": 0.0,
                    "cash_percent": 0.0,
                    "cash_is_per_share": False,
                    "right_percent": 0.0,
                    "book_close_date": None,
                    "last_trading_day": None,
                    "announcement_date": "2026-12-10",
                    "announcement_time": "08:52",
                    "ltp": 490.0,
                    "status": "proposed",
                    "status_label": "Proposed",
                    "source_kind": "disclosure",
                    "headline": "NMBMF Notice [NMBMF]",
                    "is_live": False,
                }
            ],
            {},
            {},
            ["NMBMF"],
            {},
            {"NMBMF": 490.0},
            [],
            255,
        )

    monkeypatch.setattr(fetcher, "fetch_disclosures", zero_disclosures)
    res = client.post("/api/dividends/reload", json={})
    assert res.status_code == 200
    body = res.json()
    assert body["saved"] is True
    assert body["items"][0]["symbol"] == "NMBMF"
    assert body["items"][0]["bonus_percent"] == 0.0
    assert body["items"][0]["cash_percent"] == 0.0
    assert state["snapshot"]["items"][0]["symbol"] == "NMBMF"


def test_zero_percent_agm_company_news_and_phrasings_for_new_listings():
    # Newly listed company not yet in company_map announcing 0% only via headline wording
    bnl_give = parse_disclosure_item(
        {
            "newsHeadline": "Decision not to give the dividend [NEWCO]",
            "newsBody": "For Fiscal Year: 2082-2083",
            "addedDate": "2026-12-11T10:19:05.707",
        },
        company_map={},
    )
    assert bnl_give is not None
    assert bnl_give["symbol"] == "NEWCO"
    assert bnl_give["fiscal_year"] == "2082-2083"
    assert bnl_give["bonus_percent"] == 0.0
    assert bnl_give["cash_percent"] == 0.0

    # Explicit 0% in AGM notice and company_news (including "to not declare a dividend" & "0% dividend")
    agm_zero = parse_agm_notice(
        "NEWCO",
        "New Hydro Limited",
        {
            "companyNews": {
                "newsHeadline": "1st AGM & Decision to not declare a dividend [NEWCO]",
                "newsBody": "Annual General Meeting of NEWCO\nFiscal Year: 2082-2083",
                "addedDate": "2026-12-11T11:00:00",
                "agmNotice": {
                    "bookCloseDate": "2026-12-25",
                    "cashDividend": 0.0,
                    "bonusShare": 0.0,
                },
            }
        },
    )
    assert agm_zero is not None
    assert agm_zero["bonus_percent"] == 0.0
    assert agm_zero["cash_percent"] == 0.0
    assert agm_zero["book_close_date"] == "2026-12-25"
    assert agm_zero["status"] == "agm_notice"

    news_zero = parse_company_news_item(
        "ECL",
        "Everest Colour Ltd.",
        {
            "companyNews": {
                "newsHeadline": "Board Meeting Decision [ECL]",
                "newsBody": "Approved 0% dividend for Fiscal Year: 2082-2083.",
                "addedDate": "2026-11-19T18:53:17.76",
            }
        },
    )
    assert news_zero is not None
    assert news_zero["fiscal_year"] == "2082-2083"
    assert news_zero["bonus_percent"] == 0.0
    assert news_zero["cash_percent"] == 0.0

    # Positive labeled rates inside AGM body when agmNotice defaults to 0.0 must extract real rates, not 0%
    agm_positive_body = parse_agm_notice(
        "NEWCO",
        "New Hydro Limited",
        {
            "companyNews": {
                "newsHeadline": "2nd AGM Notice [NEWCO]",
                "newsBody": (
                    "Annual General Meeting of NEWCO\nFiscal Year: 2082-2083\n"
                    "Bonus Shares: 10.0%\nCash Dividend: 0.5263%"
                ),
                "addedDate": "2026-12-11T11:00:00",
                "agmNotice": {"bonusShare": 0.0, "cashDividend": 0.0},
            }
        },
    )
    assert agm_positive_body is not None
    assert agm_positive_body["bonus_percent"] == 10.0
    assert agm_positive_body["cash_percent"] == 0.5263

    # Unrelated "per share" news with no book-close/AGM/dividend gate stays skipped
    ipo_news = parse_company_news_item(
        "NEWCO",
        "New Hydro Limited",
        {
            "companyNews": {
                "newsHeadline": "Lock-in Period Expiry [NEWCO]",
                "newsBody": "Shares were issued at Rs 100 per share.",
                "addedDate": "2026-12-11T11:00:00",
            }
        },
    )
    assert ipo_news is None

    # "10.0% cash" does not false-trigger 0% check, and unclaimed 0/0 notice in dividend endpoint is ignored
    assert (
        parse_company_news_item(
            "NEWCO",
            "New Hydro Limited",
            {
                "companyNews": {
                    "newsHeadline": "Notice [NEWCO]",
                    "newsBody": "Previously distributed 10.0% cash dividend.",
                    "addedDate": "2026-12-11T11:00:00",
                }
            },
        )
        is None
    )
    assert (
        parse_dividend_notice(
            "MPFL",
            "Manjushree Finance Limited",
            {
                "companyNews": {
                    "newsHeadline": "Notice on Unclaimed Dividend [MPFL]",
                    "newsBody": "Collect unclaimed dividend.",
                    "addedDate": "2026-12-10T10:00:00",
                    "dividendsNotice": {"bonusShare": 0.0, "cashDividend": 0.0},
                }
            },
        )
        is None
    )


def test_merge_zero_percent_with_prior_right_and_cross_year_fyless_separation():
    # Right-only arrives first, then 0% dividend in same FY -> keep both distinct
    merged_right_then_zero = merge_announcements(
        [
            {
                "symbol": "ECL",
                "company_name": "Everest Colour Ltd.",
                "fiscal_year": "2082-2083",
                "bonus_percent": 0.0,
                "cash_percent": 0.0,
                "right_percent": 50.0,
                "book_close_date": "2026-12-20",
                "announcement_date": "2026-12-01",
                "status": "proposed",
                "status_label": "Proposed",
                "source_kind": "disclosure",
            }
        ],
        [
            {
                "symbol": "ECL",
                "company_name": "Everest Colour Ltd.",
                "fiscal_year": "2082-2083",
                "bonus_percent": 0.0,
                "cash_percent": 0.0,
                "right_percent": 0.0,
                "book_close_date": None,
                "announcement_date": "2026-12-05",
                "status": "proposed",
                "status_label": "Proposed",
                "source_kind": "dividend",
            }
        ],
    )
    assert len(merged_right_then_zero) == 2
    assert any(r["right_percent"] == 50.0 for r in merged_right_then_zero)
    assert any(r["right_percent"] == 0.0 for r in merged_right_then_zero)

    # FY-less 0% announcement from > 120 days later must not collapse into last year's 0% row
    merged_cycles = merge_announcements(
        [
            {
                "symbol": "BNL",
                "company_name": "Bottlers Nepal (Balaju) Limited",
                "fiscal_year": "2081-2082",
                "bonus_percent": 0.0,
                "cash_percent": 0.0,
                "right_percent": 0.0,
                "announcement_date": "2025-11-26",
                "status": "proposed",
                "status_label": "Proposed",
                "source_kind": "dividend",
            }
        ],
        [
            {
                "symbol": "BNL",
                "company_name": "Bottlers Nepal (Balaju) Limited",
                "fiscal_year": None,
                "bonus_percent": 0.0,
                "cash_percent": 0.0,
                "right_percent": 0.0,
                "announcement_date": "2026-12-11",
                "status": "proposed",
                "status_label": "Proposed",
                "source_kind": "company_news",
            }
        ],
    )
    assert len(merged_cycles) == 2
    assert merged_cycles[0]["announcement_date"] == "2026-12-11"
    assert merged_cycles[1]["announcement_date"] == "2025-11-26"


def test_dividends_cache_headers_and_cooldown_until(isolated_dividend_service, monkeypatch):
    _, fetcher, _ = isolated_dividend_service
    monkeypatch.setenv("CRON_SECRET", "super-secret-token-123")
    monkeypatch.delenv("VERCEL_TOKEN", raising=False)
    monkeypatch.delenv("VERCEL_PROJECT_ID", raising=False)

    # Successful list load is CDN-cached with cache tag and has no active cooldown_until.
    get_ok = client.get("/api/dividends")
    assert get_ok.status_code == 200
    assert get_ok.headers["cache-control"] == index_mod.ANNOUNCEMENTS_CACHE_CONTROL
    assert get_ok.headers["vercel-cache-tag"] == "dividends"
    assert get_ok.json()["cooldown_until"] is None

    # Reload endpoints and errors are always no-store.
    reload_bad_body = client.post("/api/dividends/reload", json={"unexpected": 1})
    assert reload_bad_body.status_code == 422
    assert reload_bad_body.headers["cache-control"] == "no-store"

    reload_bad_symbol = client.post("/api/dividends/reload", json={"symbol": "BAD-1"})
    assert reload_bad_symbol.status_code == 404
    assert reload_bad_symbol.headers["cache-control"] == "no-store"

    reload_slash = client.post("/api/dividends/reload/", json={}, follow_redirects=False)
    assert reload_slash.status_code in (307, 405)
    assert reload_slash.headers["cache-control"] == "no-store"

    fetcher.should_fail = True
    reload_fail = client.post("/api/dividends/reload", json={})
    assert reload_fail.status_code == 502
    assert reload_fail.headers["cache-control"] == "no-store"

    # Wait: failed reload reserved the cooldown slot, so the next reload returns 429 no-store.
    reload_429 = client.post("/api/dividends/reload", json={})
    assert reload_429.status_code == 429
    assert reload_429.headers["cache-control"] == "no-store"

    # GET /api/dividends exposes an absolute cooldown_until timestamp matching the remaining window.
    during_cooldown = client.get("/api/dividends")
    assert during_cooldown.status_code == 200
    assert during_cooldown.headers["cache-control"] == index_mod.ANNOUNCEMENTS_CACHE_CONTROL
    cooldown_body = during_cooldown.json()
    assert cooldown_body["cooldown_until"] is not None
    parsed_until = datetime.fromisoformat(cooldown_body["cooldown_until"])
    assert parsed_until.tzinfo is not None
    remaining_from_ts = (parsed_until - datetime.now(timezone.utc)).total_seconds()
    assert abs(remaining_from_ts - cooldown_body["cooldown_remaining_seconds"]) <= 5

    # Cron endpoint is always no-store for unauthorized, failed, and successful requests.
    cron_unauth = client.post("/api/dividends/cron")
    assert cron_unauth.status_code == 401
    assert cron_unauth.headers["cache-control"] == "no-store"

    cron_slash = client.post("/api/dividends/cron/", follow_redirects=False)
    assert cron_slash.status_code in (307, 401, 405)
    assert cron_slash.headers["cache-control"] == "no-store"

    cron_fail = client.post(
        "/api/dividends/cron",
        headers={"Authorization": "Bearer super-secret-token-123"},
    )
    assert cron_fail.status_code == 502
    assert cron_fail.headers["cache-control"] == "no-store"

    fetcher.should_fail = False
    cron_ok = client.post(
        "/api/dividends/cron",
        headers={"Authorization": "Bearer super-secret-token-123"},
    )
    assert cron_ok.status_code == 200
    assert cron_ok.headers["cache-control"] == "no-store"

    # DB unavailability and unhandled errors are never cached.
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("POSTGRES_URL", raising=False)
    assert client.get("/api/dividends").headers["cache-control"] == "no-store"
    assert client.post("/api/dividends/reload", json={}).headers["cache-control"] == "no-store"
    assert (
        client.post(
            "/api/dividends/cron",
            headers={"Authorization": "Bearer super-secret-token-123"},
        ).headers["cache-control"]
        == "no-store"
    )

    no_raise_client = TestClient(index_mod.app, raise_server_exceptions=False)

    async def boom():
        raise RuntimeError("boom")

    monkeypatch.setattr(index_mod.dividend_service, "get_saved_dividends", boom)
    err_500 = no_raise_client.get("/api/dividends")
    assert err_500.status_code == 500
    assert err_500.headers["cache-control"] == "no-store"


def test_company_profile_endpoint_and_cache_headers(isolated_dividend_service, monkeypatch):
    _, fetcher, state = isolated_dividend_service
    monkeypatch.delenv("VERCEL_TOKEN", raising=False)
    monkeypatch.delenv("VERCEL_PROJECT_ID", raising=False)
    cached_store = DividendStore(cache_ttl_seconds=60)
    service = DividendService(
        store=cached_store,
        fetcher=fetcher,
        cooldown_seconds=180,
    )
    monkeypatch.setattr(index_mod, "dividend_service", service)

    # Warm the 60s in-memory snapshot with OLDCO only.
    assert client.get("/api/dividends").status_code == 200

    # Simulate another instance writing a fresh NABIL announcement to Neon.
    state["snapshot"]["items"].append(
        {
            "symbol": "NABIL",
            "company_name": "Nabil Bank Limited",
            "fiscal_year": "2082-2083",
            "bonus_percent": 10.0,
            "cash_percent": 5.0,
            "right_percent": 0.0,
            "announcement_date": "2026-12-12",
            "status": "proposed",
            "status_label": "Proposed",
            "source_kind": "disclosure",
        }
    )

    # Both /api/dividends and /api/company/{symbol} must bypass stale in-memory snapshots.
    list_after = client.get("/api/dividends")
    assert list_after.status_code == 200
    assert any(item["symbol"] == "NABIL" for item in list_after.json()["items"])

    res = client.get("/api/company/nabil")
    assert res.status_code == 200
    assert res.headers["cache-control"] == index_mod.COMPANY_PROFILE_CACHE_CONTROL
    assert res.headers["vercel-cache-tag"] == "companies, company-NABIL"
    body = res.json()
    assert body["last_updated"] == "2026-12-08T04:15:00+00:00"
    assert len(body["items"]) == 1
    assert body["items"][0]["symbol"] == "NABIL"
    assert "source_kind" not in body["items"][0]
    assert "source" not in body

    # Empty valid symbol uses a shorter cache so newly synced stocks appear quickly.
    empty = client.get("/api/company/UNLISTED")
    assert empty.status_code == 200
    assert empty.json()["items"] == []
    assert empty.headers["cache-control"] == index_mod.COMPANY_EMPTY_CACHE_CONTROL
    assert empty.headers["vercel-cache-tag"] == "companies, company-UNLISTED"

    # Invalid symbol and DB errors are never cached.
    invalid = client.get("/api/company/BAD-1")
    assert invalid.status_code == 404
    assert invalid.headers["cache-control"] == "no-store"

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("POSTGRES_URL", raising=False)
    unavailable = client.get("/api/company/NABIL")
    assert unavailable.status_code == 503
    assert unavailable.headers["cache-control"] == "no-store"


def test_reload_saves_when_only_ltp_changes(isolated_dividend_service, monkeypatch):
    _, fetcher, state = isolated_dividend_service

    async def disclosures_ltp_only():
        fetcher.calls += 1
        return [], {}, {}, ["OLDCO"], {}, {"OLDCO": 910.0}, [], 255

    monkeypatch.setattr(fetcher, "fetch_disclosures", disclosures_ltp_only)
    res = client.post("/api/dividends/reload", json={})
    assert res.status_code == 200
    body = res.json()
    assert body["saved"] is True
    assert body["items"][0]["ltp"] == 910.0
    assert state["snapshot"]["items"][0]["ltp"] == 910.0
    assert len(state["save_calls"]) == 1

    # Repeating with unchanged LTP and no fresh disclosures skips DB save.
    state["reload_at"] = None
    second = client.post("/api/dividends/reload", json={})
    assert second.status_code == 200
    assert second.json()["saved"] is False
    assert len(state["save_calls"]) == 1


def test_vercel_cache_tag_purge_and_snapshot_warmup(isolated_dividend_service, monkeypatch):
    _, fetcher, state = isolated_dividend_service
    monkeypatch.setenv("CRON_SECRET", "super-secret-token-123")
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("VERCEL_ENV", "production")
    monkeypatch.setenv("VERCEL_TOKEN", "test-vercel-token")
    monkeypatch.setenv("VERCEL_PROJECT_ID", "prj_test_123")
    monkeypatch.setenv("VERCEL_TEAM_ID", "team_test_456")

    # Long purge-backed Cache-Control applies when Vercel purge credentials are configured.
    div_res = client.get("/api/dividends")
    assert div_res.status_code == 200
    assert div_res.headers["cache-control"] == index_mod.ANNOUNCEMENTS_PURGE_CACHE_CONTROL
    assert div_res.headers["vercel-cache-tag"] == "dividends"

    comp_res = client.get("/api/company/oldco")
    assert comp_res.status_code == 200
    assert comp_res.headers["cache-control"] == index_mod.COMPANY_PROFILE_PURGE_CACHE_CONTROL
    assert comp_res.headers["vercel-cache-tag"] == "companies, company-OLDCO"

    calls = []
    fail_purge = {"value": False}

    class FakeResp:
        def __init__(self, status: int = 200) -> None:
            self.status = status

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def text(self) -> str:
            return "ok"

        async def read(self) -> bytes:
            return b"{}"

    class FakeSession:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def post(self, url, **kwargs):
            calls.append(("POST", url, kwargs))
            if fail_purge["value"]:
                raise RuntimeError("Vercel API down")
            return FakeResp(200)

        def get(self, url, **kwargs):
            calls.append(("GET", url, kwargs))
            return FakeResp(200)

    async def no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(index_mod.aiohttp, "ClientSession", FakeSession)
    monkeypatch.setattr(index_mod.asyncio, "sleep", no_sleep)

    # Global reload purges dividends + companies and warms the public production snapshot.
    reload_global = client.post(
        "/api/dividends/reload",
        json={},
        headers={"host": "nepse.example.com", "x-forwarded-proto": "https"},
    )
    assert reload_global.status_code == 200
    assert len(calls) == 2
    assert calls[0][0] == "POST"
    assert calls[0][1] == "https://api.vercel.com/v1/edge-cache/dangerously-delete-by-tags"
    assert calls[0][2]["params"] == {
        "projectIdOrName": "prj_test_123",
        "teamId": "team_test_456",
    }
    assert calls[0][2]["json"] == {
        "tags": ["dividends", "companies"],
        "target": "production",
    }
    assert calls[1][0] == "GET"
    assert calls[1][1] == "https://nepse.example.com/api/dividends"

    # Single-symbol reload purges dividends + that specific company's tag.
    calls.clear()
    state["reload_at"] = None
    reload_sym = client.post(
        "/api/dividends/reload",
        json={"symbol": "SHL"},
        headers={"host": "nepse.example.com", "x-forwarded-proto": "https"},
    )
    assert reload_sym.status_code == 200
    assert calls[0][2]["json"]["tags"] == ["dividends", "company-SHL"]
    assert calls[1][1] == "https://nepse.example.com/api/dividends"

    # Cron purges and warms too.
    calls.clear()
    cron_ok = client.post(
        "/api/dividends/cron",
        headers={
            "Authorization": "Bearer super-secret-token-123",
            "host": "nepse.example.com",
            "x-forwarded-proto": "https",
        },
    )
    assert cron_ok.status_code == 200
    assert calls[0][2]["json"]["tags"] == ["dividends", "companies"]
    assert calls[1][1] == "https://nepse.example.com/api/dividends"

    # Edge cache API errors never fail a successful DB reload.
    calls.clear()
    state["reload_at"] = None
    fail_purge["value"] = True
    reload_purge_error = client.post("/api/dividends/reload", json={})
    assert reload_purge_error.status_code == 200
    assert reload_purge_error.json()["saved"] is True


def test_upstash_redis_snapshot_cache_and_immediate_updates(
    isolated_dividend_service, monkeypatch
):
    _, _, state = isolated_dividend_service
    monkeypatch.setenv("KV_REST_API_URL", "https://example-redis.upstash.io/")
    monkeypatch.setenv("KV_REST_API_TOKEN", "test-kv-token")

    assert cache_mod.get_redis_credentials() == (
        "https://example-redis.upstash.io",
        "test-kv-token",
    )

    redis_kv: dict[str, str] = {}
    redis_ttls: dict[str, int] = {}
    neon_reads = {"snapshot": 0, "cooldown": 0}
    fail_redis = {"value": False}

    def counted_load():
        neon_reads["snapshot"] += 1
        return copy.deepcopy(state["snapshot"])

    def counted_cooldown(seconds):
        neon_reads["cooldown"] += 1
        if state["reload_at"] is None:
            return 0
        return max(0, int(state["reload_at"] + seconds - time.monotonic()))

    monkeypatch.setattr("api.dividends.load_dividend_snapshot", counted_load)
    monkeypatch.setattr("api.dividends.get_reload_cooldown_remaining", counted_cooldown)

    class FakeRedisResponse:
        def __init__(self, status: int, body: Any) -> None:
            self.status = status
            self._body = body

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def json(self):
            return self._body

        async def text(self) -> str:
            return str(self._body)

    class FakeRedisSession:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def post(self, url, *, headers=None, json=None):
            assert url == "https://example-redis.upstash.io/pipeline"
            assert headers["Authorization"] == "Bearer test-kv-token"
            if fail_redis["value"]:
                return FakeRedisResponse(500, "redis down")
            results = []
            for cmd in json:
                op = cmd[0]
                key = cmd[1]
                if op == "GET":
                    results.append({"result": redis_kv.get(key)})
                elif op == "SET":
                    redis_kv[key] = cmd[2]
                    if len(cmd) >= 5 and cmd[3] == "EX":
                        redis_ttls[key] = int(cmd[4])
                    results.append({"result": "OK"})
            return FakeRedisResponse(200, results)

    monkeypatch.setattr(cache_mod.aiohttp, "ClientSession", FakeRedisSession)

    # 1. Cold Redis read loads Neon once, warms Redis, and sends no-store (since no VERCEL_TOKEN).
    first = client.get("/api/dividends")
    assert first.status_code == 200
    assert first.headers["cache-control"] == "no-store"
    assert neon_reads == {"snapshot": 1, "cooldown": 1}
    assert cache_mod.REDIS_SNAPSHOT_KEY in redis_kv
    assert first.json()["items"][0]["symbol"] == "OLDCO"

    # 2. Subsequent visitor reads /api/dividends and /api/company/OLDCO without touching Neon.
    second = client.get("/api/dividends")
    assert second.status_code == 200
    assert second.headers["cache-control"] == "no-store"
    assert neon_reads == {"snapshot": 1, "cooldown": 1}

    comp = client.get("/api/company/oldco")
    assert comp.status_code == 200
    assert comp.headers["cache-control"] == "no-store"
    assert comp.json()["items"][0]["symbol"] == "OLDCO"
    assert neon_reads == {"snapshot": 1, "cooldown": 1}

    # 3. Check Updates saves to Neon AND updates Redis so every new visitor immediately sees TESTCO.
    reload_res = client.post("/api/dividends/reload", json={})
    assert reload_res.status_code == 200
    assert reload_res.json()["saved"] is True
    assert redis_ttls[cache_mod.REDIS_COOLDOWN_KEY] == 180

    neon_reads_before_new_user = dict(neon_reads)
    new_user = client.get("/api/dividends")
    assert new_user.status_code == 200
    new_body = new_user.json()
    assert new_body["items"][0]["symbol"] == "TESTCO"
    assert new_body["cooldown_remaining_seconds"] > 0
    assert new_body["cooldown_until"] is not None
    assert neon_reads == neon_reads_before_new_user

    new_company_user = client.get("/api/company/TESTCO")
    assert new_company_user.status_code == 200
    assert new_company_user.json()["items"][0]["symbol"] == "TESTCO"
    assert neon_reads == neon_reads_before_new_user

    # 4. Adding VERCEL_TOKEN + VERCEL_PROJECT_ID alongside Redis restores purge-backed CDN caching.
    monkeypatch.setenv("VERCEL_TOKEN", "test-vercel-token")
    monkeypatch.setenv("VERCEL_PROJECT_ID", "prj_test_123")
    cdn_enabled = client.get("/api/dividends")
    assert cdn_enabled.status_code == 200
    assert cdn_enabled.headers["cache-control"] == index_mod.ANNOUNCEMENTS_PURGE_CACHE_CONTROL

    # 5. Redis outages fall back cleanly to Neon without breaking public reads.
    monkeypatch.delenv("VERCEL_TOKEN", raising=False)
    monkeypatch.delenv("VERCEL_PROJECT_ID", raising=False)
    fail_redis["value"] = True
    fallback = client.get("/api/dividends")
    assert fallback.status_code == 200
    assert fallback.json()["items"][0]["symbol"] == "TESTCO"
    assert neon_reads["snapshot"] == neon_reads_before_new_user["snapshot"] + 1


def test_merge_deduplicates_mshl_sahas_and_rounding_duplicates():
    # MSHL: 2082-2083 dividend + 5th AGM call + 2083-2084 AGM Newspaper Notice on same book close -> single 2082-2083 row
    mshl_records = [
        {
            "symbol": "MSHL",
            "company_name": "Mid Solu Hydropower Limited",
            "fiscal_year": "2082-2083",
            "bonus_percent": 15.0,
            "cash_percent": 0.789,
            "right_percent": 0.0,
            "book_close_date": None,
            "announcement_date": "2026-09-21",
            "status": "proposed",
            "status_label": "Proposed",
            "source_kind": "dividend",
        },
        {
            "symbol": "MSHL",
            "company_name": "Mid Solu Hydropower Limited",
            "fiscal_year": "2083-2084",
            "bonus_percent": 15.0,
            "cash_percent": 0.789,
            "right_percent": 0.0,
            "book_close_date": "2026-12-29",
            "announcement_date": "2026-12-11",
            "announcement_time": "14:38",
            "status": "agm_notice",
            "status_label": "AGM Notice",
            "source_kind": "agm",
        },
        {
            "symbol": "MSHL",
            "company_name": "Mid Solu Hydropower Limited",
            "fiscal_year": "2082-2083",
            "bonus_percent": 15.0,
            "cash_percent": 0.789,
            "right_percent": 0.0,
            "book_close_date": "2026-12-29",
            "announcement_date": "2026-12-11",
            "announcement_time": "10:51",
            "status": "agm_notice",
            "status_label": "AGM Notice",
            "source_kind": "agm",
        },
    ]
    merged_mshl = merge_announcements([], mshl_records, holidays=set())
    assert len(merged_mshl) == 1
    assert merged_mshl[0]["fiscal_year"] == "2082-2083"
    assert merged_mshl[0]["book_close_date"] == "2026-12-29"
    assert merged_mshl[0]["last_trading_day"] == "2026-12-28"
    assert merged_mshl[0]["status"] == "agm_notice"

    # SAHAS: 2082-2083 dividend/AGM + FY-less Book Close notice that adds 100% right -> single merged 2082-2083 entry
    sahas_records = [
        {
            "symbol": "SAHAS",
            "company_name": "Sahas Urja Limited",
            "fiscal_year": "2082-2083",
            "bonus_percent": 23.75,
            "cash_percent": 1.25,
            "right_percent": 0.0,
            "book_close_date": "2027-01-01",
            "announcement_date": "2026-12-22",
            "announcement_time": "19:20",
            "status": "agm_notice",
            "status_label": "AGM Notice",
            "source_kind": "agm",
        },
        {
            "symbol": "SAHAS",
            "company_name": "Sahas Urja Limited",
            "fiscal_year": None,
            "bonus_percent": 23.75,
            "cash_percent": 1.25,
            "right_percent": 100.0,
            "book_close_date": "2027-01-01",
            "announcement_date": "2026-12-22",
            "announcement_time": "18:31",
            "status": "proposed",
            "status_label": "Proposed",
            "source_kind": "company_news",
        },
    ]
    merged_sahas = merge_announcements([], sahas_records, holidays=set())
    assert len(merged_sahas) == 1
    assert merged_sahas[0]["fiscal_year"] == "2082-2083"
    assert merged_sahas[0]["bonus_percent"] == 23.75
    assert merged_sahas[0]["cash_percent"] == 1.25
    assert merged_sahas[0]["right_percent"] == 100.0

    # Rounding tolerance (SMPDA 0.21 vs 0.2105) + NIL right-only absorption when dividend already exists in same FY
    other_records = [
        {
            "symbol": "SMPDA",
            "company_name": "Sampada Laghubitta",
            "fiscal_year": "2082-2083",
            "bonus_percent": 4.0,
            "cash_percent": 0.21,
            "right_percent": 0.0,
            "book_close_date": None,
            "announcement_date": "2026-11-19",
            "status": "proposed",
            "status_label": "Proposed",
            "source_kind": "dividend",
        },
        {
            "symbol": "SMPDA",
            "company_name": "Sampada Laghubitta",
            "fiscal_year": None,
            "bonus_percent": 4.0,
            "cash_percent": 0.2105,
            "right_percent": 0.0,
            "book_close_date": "2027-01-06",
            "announcement_date": "2026-12-11",
            "status": "proposed",
            "status_label": "Proposed",
            "source_kind": "company_news",
        },
        {
            "symbol": "NIL",
            "company_name": "Neco Insurance Limited",
            "fiscal_year": "2080-2081",
            "bonus_percent": 7.0,
            "cash_percent": 0.3684,
            "right_percent": 0.0,
            "book_close_date": "2025-05-13",
            "announcement_date": "2025-05-11",
            "status": "approved",
            "status_label": "Approved",
            "source_kind": "dividend",
        },
        {
            "symbol": "NIL",
            "company_name": "Neco Insurance Limited",
            "fiscal_year": "2080-2081",
            "bonus_percent": 0.0,
            "cash_percent": 0.0,
            "right_percent": 25.0,
            "book_close_date": None,
            "announcement_date": "2025-01-28",
            "status": "approved",
            "status_label": "Approved",
            "source_kind": "corporate_action",
        },
        {
            "symbol": "NIL",
            "company_name": "Neco Insurance Limited",
            "fiscal_year": None,
            "bonus_percent": 0.0,
            "cash_percent": 0.0,
            "right_percent": 25.0,
            "book_close_date": "2025-01-31",
            "announcement_date": "2025-01-19",
            "status": "proposed",
            "status_label": "Proposed",
            "source_kind": "company_news",
        },
    ]
    merged_other = merge_announcements([], other_records, holidays=set())
    smpda_rows = [r for r in merged_other if r["symbol"] == "SMPDA"]
    nil_rows = [r for r in merged_other if r["symbol"] == "NIL"]
    assert len(smpda_rows) == 1
    assert smpda_rows[0]["fiscal_year"] == "2082-2083"
    assert smpda_rows[0]["book_close_date"] == "2027-01-06"
    assert len(nil_rows) == 2
    assert all(r["fiscal_year"] == "2080-2081" for r in nil_rows)


def test_resolve_book_close_require_symbol_match_blocks_cross_symbol_leakage():
    records = [
        {
            "symbol": "SMH",
            "company_name": "Supermai Hydropower Limited",
            "fiscal_year": "2082-2083",
            "bonus_percent": 14.0,
            "cash_percent": 4.421,
            "right_percent": 0.0,
            "book_close_date": None,
            "announcement_date": "2026-11-08",
        }
    ]
    global_disclosures = [
        {
            "newsHeadline": "नवौँ वार्षिक साधारण सभा",
            "newsBody": "Annual General Meeting of UNLISTED\nBook Close Date: 2027-01-05",
            "addedDate": "2026-12-23T10:00:00",
        }
    ]
    resolve_book_close_from_news(
        records, global_disclosures, require_symbol_match=True, holidays=set()
    )
    assert records[0]["book_close_date"] is None


def test_reload_times_out_cleanly_instead_of_hanging(isolated_dividend_service, monkeypatch):
    import asyncio as _asyncio

    _, fetcher, _ = isolated_dividend_service
    monkeypatch.setattr("api.dividends.LIVE_FETCH_TIMEOUT_SECONDS", 0.05)

    async def hanging_disclosures():
        await _asyncio.sleep(2.0)
        return [], {}, {}, [], {}, {}, [], 0

    monkeypatch.setattr(fetcher, "fetch_disclosures", hanging_disclosures)
    res = client.post("/api/dividends/reload", json={})
    assert res.status_code == 502
    assert "Could not refresh announcements right now" in res.json()["message"]


def test_merge_consolidates_existing_db_cross_fy_duplicates():
    # Even if stale duplicate MSHL rows already exist in Neon, merge_announcements collapses them
    # into the canonical completed FY and refreshes last_trading_day for holidays/Sat-Sun.
    existing_rows = [
        {
            "symbol": "MSHL",
            "company_name": "Mid Solu Hydropower Limited",
            "fiscal_year": "2083-2084",
            "bonus_percent": 15.0,
            "cash_percent": 0.789,
            "right_percent": 0.0,
            "book_close_date": "2026-12-29",
            "last_trading_day": "2026-12-28",
            "announcement_date": "2026-12-11",
            "announcement_time": "14:38",
            "status": "agm_notice",
            "status_label": "AGM Notice",
            "source_kind": "agm",
        },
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
            "announcement_time": "10:51",
            "status": "agm_notice",
            "status_label": "AGM Notice",
            "source_kind": "agm",
        },
    ]
    merged = merge_announcements(existing_rows, [], holidays=set())
    assert len(merged) == 1
    assert merged[0]["fiscal_year"] == "2082-2083"
    assert merged[0]["book_close_date"] == "2026-12-29"
    assert merged[0]["last_trading_day"] == "2026-12-28"


def test_create_nepse_client_injects_default_http_timeout(monkeypatch):
    from api.db import create_nepse_client
    import nepse_data_api

    observed: list[tuple[str, str, object]] = []

    def fake_session_request(self, method, url, **kwargs):
        observed.append((method, url, kwargs.get("timeout")))
        return object()

    def fake_authenticate(self):
        self.session.request("GET", "https://example.invalid/token")

    monkeypatch.setattr("requests.Session.request", fake_session_request)
    monkeypatch.setattr(nepse_data_api.Nepse, "authenticate", fake_authenticate)

    nepse_client = create_nepse_client(enable_cache=False)
    nepse_client.session.request("POST", "https://example.invalid/data")
    nepse_client.session.request("GET", "https://example.invalid/custom", timeout=2.5)

    assert observed == [
        ("GET", "https://example.invalid/token", (5.0, 10.0)),
        ("POST", "https://example.invalid/data", (5.0, 10.0)),
        ("GET", "https://example.invalid/custom", 2.5),
    ]

