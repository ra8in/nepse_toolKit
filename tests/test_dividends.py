"""Unit and API tests for NEPSE Latest Dividends, Blob storage, cooldown, and cron auth."""

from __future__ import annotations

import json
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

import api.index as index_mod
from api.dividends import (
    DividendService,
    DividendStore,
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

    # 2026-12-13 is Sunday -> Friday (11) & Saturday (12) closed -> Thursday 2026-12-10
    assert calculate_last_trading_day("2026-12-13") == "2026-12-10"
    # 2026-12-15 is Tuesday -> previous day 2026-12-14 is Monday (trading day)
    assert calculate_last_trading_day("2026-12-15") == "2026-12-14"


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
        )

    async def fetch_symbol(self, symbol: str):
        self.calls += 1
        if self.should_fail:
            raise RuntimeError("NEPSE unreachable")
        return (
            [
                {
                    "symbol": symbol.upper(),
                    "company_name": f"{symbol.upper()} Company",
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
            {symbol.upper(): 620.0},
        )

    async def fetch_batch(self, cursor: int = 0, batch_size: int = 25):
        self.calls += 1
        if self.should_fail:
            raise RuntimeError("NEPSE timeout")
        items, *_, ltp_map, raw_disclosures = await self.fetch_disclosures()
        return {
            "items": items,
            "raw_disclosures": raw_disclosures,
            "ltp_map": ltp_map,
            "next_cursor": 1,
            "total_companies": 281,
            "errors": 0,
        }


@pytest.fixture
def isolated_dividend_service(tmp_path, monkeypatch):
    cache_file = tmp_path / "dividends.json"
    cache_file.write_text(
        json.dumps(
            {
                "last_updated": "2026-12-08T04:15:00+00:00",
                "batch_cursor": 0,
                "total_companies": 281,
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
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("api.dividends.LOCAL_CACHE_PATH", cache_file)
    monkeypatch.setattr("api.dividends.TEMP_CACHE_PATH", tmp_path / "tmp_dividends.json")
    monkeypatch.delenv("BLOB_READ_WRITE_TOKEN", raising=False)
    monkeypatch.delenv("VERCEL_BLOB_READ_WRITE_TOKEN", raising=False)
    monkeypatch.delenv("BLOB_STORE_ID", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("POSTGRES_URL", raising=False)

    fake_fetcher = FakeFetcher()
    service = DividendService(
        store=DividendStore(cache_ttl_seconds=0),
        fetcher=fake_fetcher,
        cooldown_seconds=180,
    )
    monkeypatch.setattr(index_mod, "dividend_service", service)
    return service, fake_fetcher, cache_file


def test_get_dividends_never_calls_nepse(isolated_dividend_service):
    service, fetcher, _ = isolated_dividend_service
    res = client.get("/api/dividends")
    assert res.status_code == 200
    data = res.json()
    assert fetcher.calls == 0
    assert data["last_updated"] == "2026-12-08T04:15:00+00:00"
    assert data["items"][0]["symbol"] == "OLDCO"


def test_reload_enforces_cooldown_and_saves_merged_records(isolated_dividend_service):
    service, fetcher, cache_file = isolated_dividend_service

    # First live reload succeeds and saves merged records to cache/Blob
    res = client.post("/api/dividends/reload", json={})
    assert res.status_code == 200
    body = res.json()
    assert fetcher.calls == 1
    assert body["reloaded_at"] is not None
    assert body["saved"] is True
    assert body["items"][0]["symbol"] == "TESTCO"
    assert body["items"][0]["is_live"] is True

    # Saved file must now include TESTCO cleanly (without transient is_live marker)
    saved_after = json.loads(cache_file.read_text(encoding="utf-8"))
    assert saved_after["items"][0]["symbol"] == "TESTCO"
    assert "is_live" not in saved_after["items"][0]
    assert any(item["symbol"] == "OLDCO" for item in saved_after["items"])

    # Subsequent GET /api/dividends returns persisted TESTCO without calling NEPSE
    after_get = client.get("/api/dividends").json()
    assert after_get["items"][0]["symbol"] == "TESTCO"
    assert fetcher.calls == 1

    # Immediate second reload hits 429 cooldown without calling NEPSE
    second = client.post("/api/dividends/reload", json={})
    assert second.status_code == 429
    assert second.json()["cooldown_remaining_seconds"] > 0
    assert fetcher.calls == 1


def test_reload_single_symbol_and_invalid_symbol_check(isolated_dividend_service):
    service, fetcher, _ = isolated_dividend_service

    bad = client.post("/api/dividends/reload", json={"symbol": "BAD SYMBOL!"})
    assert bad.status_code == 404
    assert fetcher.calls == 0
    assert service.cooldown_remaining() == 0

    ok = client.post("/api/dividends/reload", json={"symbol": "NABIL"})
    assert ok.status_code == 200
    data = ok.json()
    assert data["reloaded_symbol"] == "NABIL"
    assert data["items"][0]["symbol"] == "NABIL"


def test_reload_failure_keeps_saved_list_intact(isolated_dividend_service):
    _, fetcher, cache_file = isolated_dividend_service
    fetcher.should_fail = True

    res = client.post("/api/dividends/reload", json={})
    assert res.status_code == 502
    assert "last saved list" in res.json()["message"]

    saved = client.get("/api/dividends").json()
    assert saved["items"][0]["symbol"] == "OLDCO"


def test_frontend_page_routes_serve_html_and_keep_api():
    for path in (
        "/home",
        "/announcements",
        "/dividends",
        "/latest-dividends",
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
    _, fetcher, cache_file = isolated_dividend_service

    # Unconfigured CRON_SECRET fails closed with 503
    monkeypatch.delenv("CRON_SECRET", raising=False)
    assert client.post("/api/dividends/cron").status_code == 503

    # Wrong or missing Authorization returns 401
    monkeypatch.setenv("CRON_SECRET", "super-secret-token-123")
    assert client.post("/api/dividends/cron").status_code == 401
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
    assert client.get("/api/dividends").json()["items"][0]["symbol"] == "OLDCO"

    # Successful cron update writes new data
    fetcher.should_fail = False
    ok = client.post(
        "/api/dividends/cron",
        headers={"Authorization": "Bearer super-secret-token-123"},
    )
    assert ok.status_code == 200
    assert ok.json()["status"] == "updated"
    saved_after = json.loads(cache_file.read_text(encoding="utf-8"))
    assert saved_after["items"][0]["symbol"] == "TESTCO"


@pytest.mark.anyio
async def test_vercel_blob_store_reads_writes_with_private_fallback(monkeypatch):
    from vercel import blob as vercel_blob
    from vercel.blob.errors import BlobAccessError

    stored = {}

    async def fake_put(pathname, body, *, access, **kwargs):
        if access == "public":
            raise BlobAccessError("Store is private")
        stored["pathname"] = pathname
        stored["body"] = body
        stored["access"] = access
        stored["kwargs"] = kwargs
        return type("PutRes", (), {"url": "https://example.blob.vercel-storage.com/dividends.json"})()

    async def fake_get(pathname, *, access):
        if access == "public":
            raise BlobAccessError("Store is private")
        return type("GetRes", (), {"body": stored["body"]})()

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("POSTGRES_URL", raising=False)
    monkeypatch.setenv("BLOB_READ_WRITE_TOKEN", "vercel_blob_rw_test_123")
    monkeypatch.setattr(vercel_blob, "put_blob", fake_put)
    monkeypatch.setattr(vercel_blob, "get_blob", fake_get)

    store = DividendStore(cache_ttl_seconds=0)
    await store.save({"last_updated": "2026-12-08T12:00:00+00:00", "items": [{"symbol": "GVL"}]})
    assert stored["pathname"] == "dividends.json"
    assert stored["access"] == "private"
    assert stored["kwargs"]["allow_overwrite"] is True
    assert stored["kwargs"]["add_random_suffix"] is False

    loaded = await store.load()
    assert loaded["source"] == "vercel_blob"
    assert loaded["items"][0]["symbol"] == "GVL"


def test_blob_oidc_detection_and_readonly_fallback(tmp_path, monkeypatch):
    from api.dividends import _blob_configured

    monkeypatch.delenv("BLOB_READ_WRITE_TOKEN", raising=False)
    monkeypatch.delenv("VERCEL_BLOB_READ_WRITE_TOKEN", raising=False)
    monkeypatch.delenv("BLOB_STORE_ID", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("POSTGRES_URL", raising=False)
    assert _blob_configured() is False

    # OIDC mode (BLOB_STORE_ID without BLOB_READ_WRITE_TOKEN) must be recognized
    monkeypatch.setenv("BLOB_STORE_ID", "store_oidc_123")
    assert _blob_configured() is True
    monkeypatch.delenv("BLOB_STORE_ID", raising=False)

    # Custom-prefixed Vercel Blob token (*_READ_WRITE_TOKEN) must be auto-detected
    monkeypatch.setenv("NEPSE_READ_WRITE_TOKEN", "vercel_blob_rw_custom_secret")
    assert _blob_configured() is True
    monkeypatch.delenv("NEPSE_READ_WRITE_TOKEN", raising=False)
    monkeypatch.delenv("BLOB_READ_WRITE_TOKEN", raising=False)

    # Read-only LOCAL_CACHE_PATH falls back cleanly to writable TEMP_CACHE_PATH
    temp_file = tmp_path / "fallback_dividends.json"
    monkeypatch.setattr("api.dividends.TEMP_CACHE_PATH", temp_file)
    monkeypatch.setattr("api.dividends.LOCAL_CACHE_PATH", Path("/proc/readonly/dividends.json"))
    store = DividendStore(cache_ttl_seconds=0)
    saved = store.save_local_cache({"last_updated": "2026-12-08T12:00:00+00:00", "items": [{"symbol": "KBL"}]})
    assert saved["source"] == "temp_cache"
    assert json.loads(temp_file.read_text(encoding="utf-8"))["items"][0]["symbol"] == "KBL"

