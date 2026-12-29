"""Tests for the BS/AD NEPSE calendar service and API endpoint."""

import datetime as dt

from fastapi.testclient import TestClient

from api import calendar as cal_mod
from api import index as index_mod
from api.index import app

client = TestClient(app)


def test_build_calendar_month_poush_2083_with_mocked_holidays(monkeypatch):
    cal_mod.clear_holiday_cache()
    monkeypatch.setattr(
        cal_mod,
        "get_nepal_today_bs",
        lambda: (2083, 9, 10, "2026-12-25"),
    )
    monkeypatch.setattr(
        cal_mod,
        "fetch_nepse_holidays_for_ad_year",
        lambda ad_year: (
            {
                "2026-12-25": ["Christmas Day"],
                "2026-12-30": ["Tamu Lhosar"],
            }
            if ad_year == 2026
            else {},
            True,
        ),
    )

    payload = cal_mod.build_calendar_month(year_bs=2083, month_bs=9)

    assert payload["mode"] == "bs"
    assert payload["year"] == 2083
    assert payload["month"] == 9
    assert payload["year_bs"] == 2083
    assert payload["month_bs"] == 9
    assert payload["month_name_en"] == "Poush"
    assert payload["days_in_month"] == len(payload["days"])
    assert payload["holidays_available"] is True

    day_10 = next(d for d in payload["days"] if d["day_bs"] == 10)
    assert day_10["ad_date"] == "2026-12-25"
    assert day_10["is_today"] is True
    assert day_10["is_weekend"] is False  # Friday
    assert day_10["holiday_name"] == "Christmas Day"
    assert day_10["is_market_open"] is False

    day_11 = next(d for d in payload["days"] if d["day_bs"] == 11)
    assert day_11["is_weekend"] is True  # Saturday
    assert day_11["is_market_open"] is False

    day_12 = next(d for d in payload["days"] if d["day_bs"] == 12)
    assert day_12["is_weekend"] is True  # Sunday
    assert day_12["is_market_open"] is False

    day_15 = next(d for d in payload["days"] if d["day_bs"] == 15)
    assert day_15["ad_date"] == "2026-12-30"
    assert day_15["is_weekend"] is False  # Wednesday
    assert day_15["holiday_name"] == "Tamu Lhosar"
    assert day_15["is_holiday"] is True
    assert day_15["is_market_open"] is False

    assert any(h["day_bs"] == 15 and h["name"] == "Tamu Lhosar" for h in payload["holidays"])


def test_build_calendar_month_ad_mode_december_2026(monkeypatch):
    cal_mod.clear_holiday_cache()
    monkeypatch.setattr(
        cal_mod,
        "get_nepal_today_bs",
        lambda: (2083, 9, 10, "2026-12-25"),
    )
    monkeypatch.setattr(
        cal_mod,
        "fetch_nepse_holidays_for_ad_year",
        lambda ad_year: (
            {
                "2026-12-25": ["Christmas Day"],
                "2026-12-30": ["Tamu Lhosar"],
            }
            if ad_year == 2026
            else {},
            True,
        ),
    )

    payload = cal_mod.build_calendar_month(year=2026, month=12, mode="ad")

    assert payload["mode"] == "ad"
    assert payload["year"] == 2026
    assert payload["month"] == 12
    assert payload["year_ad"] == 2026
    assert payload["month_ad"] == 12
    assert payload["month_name_en"] == "December"
    assert payload["days_in_month"] == 31
    assert payload["start_weekday"] == 2  # 2026-12-01 is Tuesday (0=Sun..6=Sat)
    assert payload["bs_span"] == "Mangsir - Poush 2083"

    dec_25 = next(d for d in payload["days"] if d["day_ad"] == 25)
    assert dec_25["bs_date"] == "2083-09-10"
    assert dec_25["day_bs"] == 10
    assert dec_25["month_bs_name_en"] == "Poush"
    assert dec_25["is_today"] is True
    assert dec_25["holiday_name"] == "Christmas Day"
    assert dec_25["is_market_open"] is False

    dec_27 = next(d for d in payload["days"] if d["day_ad"] == 27)
    assert dec_27["is_weekend"] is True  # Sunday
    assert dec_27["is_market_open"] is False

    assert any(
        h["ad_date"] == "2026-12-30"
        and h["bs_label"] == "Poush 15"
        and h["name"] == "Tamu Lhosar"
        for h in payload["holidays"]
    )


def test_calendar_endpoint_supports_bs_and_ad_modes_and_validates_params(monkeypatch):
    monkeypatch.setattr(
        cal_mod,
        "fetch_nepse_holidays_for_ad_year",
        lambda ad_year: ({}, True),
    )

    resp_bs = client.get("/api/calendar?year=2083&month=7")
    assert resp_bs.status_code == 200
    data_bs = resp_bs.json()
    assert data_bs["mode"] == "bs"
    assert data_bs["year_bs"] == 2083
    assert data_bs["month_bs"] == 7
    assert data_bs["month_name_en"] == "Kartik"
    assert data_bs["days_in_month"] == 30

    resp_ad = client.get("/api/calendar?mode=ad&year=2026&month=12")
    assert resp_ad.status_code == 200
    data_ad = resp_ad.json()
    assert data_ad["mode"] == "ad"
    assert data_ad["year_ad"] == 2026
    assert data_ad["month_ad"] == 12
    assert data_ad["month_name_en"] == "December"
    assert data_ad["days_in_month"] == 31

    bad_month = client.get("/api/calendar?year=2083&month=13")
    assert bad_month.status_code == 400
    assert "between 1 and 12" in bad_month.json()["message"]

    bad_mode = client.get("/api/calendar?mode=xyz")
    assert bad_mode.status_code == 400
    assert "must be 'bs' or 'ad'" in bad_mode.json()["message"]

    pre_2083_bs = client.get("/api/calendar?year=2082&month=12")
    assert pre_2083_bs.status_code == 400
    assert "2083" in pre_2083_bs.json()["message"]

    pre_2026_ad = client.get("/api/calendar?mode=ad&year=2025&month=12")
    assert pre_2026_ad.status_code == 400
    assert "2026" in pre_2026_ad.json()["message"]

    min_bs = client.get("/api/calendar?year=2083&month=1")
    assert min_bs.status_code == 200
    assert min_bs.json()["prev_month"] is None



def test_fetch_nepse_holidays_db_first_backfill_and_stale_fallback(monkeypatch):
    cal_mod.clear_holiday_cache()
    monkeypatch.setattr(cal_mod, "database_configured", lambda: True)

    live_calls = []
    saved_calls = []

    # 1. Fresh DB hit -> does NOT call live NEPSE API
    monkeypatch.setattr(
        cal_mod,
        "load_nepse_holidays",
        lambda ad_year: (
            {"2026-12-25": ["Christmas Day"]},
            dt.datetime.now(dt.timezone.utc),
        ),
    )
    monkeypatch.setattr(
        cal_mod,
        "_fetch_live_nepse_holidays",
        lambda ad_year: live_calls.append(ad_year) or [],
    )
    holidays, ok = cal_mod.fetch_nepse_holidays_for_ad_year(2026)
    assert ok is True
    assert holidays == {"2026-12-25": ["Christmas Day"]}
    assert live_calls == []

    # 2. Missing in DB -> fetches live NEPSE and saves into DB
    cal_mod.clear_holiday_cache()
    monkeypatch.setattr(cal_mod, "load_nepse_holidays", lambda ad_year: ({}, None))
    monkeypatch.setattr(
        cal_mod,
        "_fetch_live_nepse_holidays",
        lambda ad_year: live_calls.append(ad_year)
        or [{"holidayDate": "2027-01-11", "holidayDescription": "Prithvi Jayanti"}],
    )
    monkeypatch.setattr(
        cal_mod,
        "save_nepse_holidays",
        lambda ad_year, raw: saved_calls.append((ad_year, len(raw)))
        or {"ad_year": ad_year, "holidays_saved": len(raw)},
    )
    holidays_2027, ok_2027 = cal_mod.fetch_nepse_holidays_for_ad_year(2027)
    assert ok_2027 is True
    assert holidays_2027 == {"2027-01-11": ["Prithvi Jayanti"]}
    assert live_calls == [2027]
    assert saved_calls == [(2027, 1)]

    # 3. Stale DB + live NEPSE failure -> returns stale DB holidays cleanly
    cal_mod.clear_holiday_cache()
    stale_time = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=5)
    monkeypatch.setattr(
        cal_mod,
        "load_nepse_holidays",
        lambda ad_year: ({"2026-12-30": ["Tamu Lhosar"]}, stale_time),
    )
    monkeypatch.setattr(cal_mod, "_fetch_live_nepse_holidays", lambda ad_year: None)
    stale_holidays, ok_stale = cal_mod.fetch_nepse_holidays_for_ad_year(2026)
    assert ok_stale is True
    assert stale_holidays == {"2026-12-30": ["Tamu Lhosar"]}


def test_calendar_cron_endpoint_requires_secret_and_syncs_holidays(monkeypatch):
    monkeypatch.setenv("CRON_SECRET", "calendar-secret-123")

    unauth = client.post("/api/calendar/cron")
    assert unauth.status_code == 401

    monkeypatch.setattr(
        index_mod,
        "sync_nepse_holidays",
        lambda force=True: {
            "years_checked": [2025, 2026, 2027],
            "years_synced": [2025, 2026, 2027],
            "holidays_saved": 84,
            "source": "neon",
        },
    )
    ok = client.post(
        "/api/calendar/cron",
        headers={"Authorization": "Bearer calendar-secret-123"},
    )
    assert ok.status_code == 200
    assert ok.json()["holidays_saved"] == 84
    assert ok.json()["years_synced"] == [2025, 2026, 2027]



def test_fetch_nepse_holidays_backs_off_after_db_error(monkeypatch):
    cal_mod.clear_holiday_cache()
    monkeypatch.setattr(cal_mod, "database_configured", lambda: True)

    db_calls = []

    def fail_db(ad_year):
        db_calls.append(ad_year)
        raise RuntimeError("db auth failed")

    monkeypatch.setattr(cal_mod, "load_nepse_holidays", fail_db)
    monkeypatch.setattr(
        cal_mod,
        "_fetch_live_nepse_holidays",
        lambda ad_year: [{"holidayDate": f"{ad_year}-01-15", "holidayDescription": "Maghe Sankranti"}],
    )

    h1, ok1 = cal_mod.fetch_nepse_holidays_for_ad_year(2026)
    h2, ok2 = cal_mod.fetch_nepse_holidays_for_ad_year(2027)
    assert ok1 is True and ok2 is True
    assert h1 == {"2026-01-15": ["Maghe Sankranti"]}
    assert h2 == {"2027-01-15": ["Maghe Sankranti"]}
    assert db_calls == [2026]  # second AD year skipped broken DB during cooldown
    cal_mod.clear_holiday_cache()


def test_build_calendar_month_attaches_nepse_index_ohlcv_and_summary(monkeypatch):
    cal_mod.clear_holiday_cache()
    monkeypatch.setattr(cal_mod, "get_nepal_today_bs", lambda: (2083, 9, 8, "2026-12-23"))
    monkeypatch.setattr(cal_mod, "fetch_nepse_holidays_for_ad_year", lambda ad_year: ({}, True))
    monkeypatch.setattr(
        cal_mod,
        "get_nepse_index_history_for_range",
        lambda start_date, end_date: (
            {
                "2026-12-21": {
                    "open": 2560.0,
                    "high": 2570.0,
                    "low": 2550.0,
                    "close": 2561.23,
                    "change": -10.0,
                    "percent_change": -0.39,
                    "volume": 8000000,
                },
                "2026-12-22": {
                    "open": 2561.16,
                    "high": 2568.75,
                    "low": 2550.72,
                    "close": 2568.75,
                    "change": 7.52,
                    "percent_change": 0.29,
                    "volume": 8731331,
                },
                "2026-12-23": {
                    "open": 2566.35,
                    "high": 2579.54,
                    "low": 2564.76,
                    "close": 2573.58,
                    "change": 4.82,
                    "percent_change": 0.18,
                    "volume": 11749406,
                },
            },
            True,
        ),
    )

    payload = cal_mod.build_calendar_month(year_bs=2083, month_bs=9)
    assert payload["nepse_index_available"] is True
    assert payload["summary"]["up_days"] == 2
    assert payload["summary"]["down_days"] == 1
    assert payload["summary"]["flat_days"] == 0
    assert payload["summary"]["month_change"] == 2.35  # 2573.58 - (2561.23 - (-10.0))

    day_8 = next(d for d in payload["days"] if d["day_bs"] == 8)
    assert day_8["ad_date"] == "2026-12-23"
    assert day_8["nepse"]["percent_change"] == 0.18
    assert day_8["nepse"]["volume"] == 11749406


def test_get_nepse_index_history_rounds_pct_instead_of_truncating(monkeypatch):
    cal_mod.clear_holiday_cache()
    monkeypatch.setattr(cal_mod, "database_configured", lambda: True)
    monkeypatch.setattr(
        cal_mod,
        "load_index_history",
        lambda index_id, start_date, end_date, limit: [
            {
                "business_date": "2026-12-18",
                "open": 2571.19,
                "high": 2575.0,
                "low": 2565.0,
                "close": 2571.38,
                "change": 0.13,
                "percent_change": 0.0,  # NEPSE API truncates 0.005056 -> 0.0
                "turnover_value": 1000.0,
                "volume": 500,
                "transactions": 10,
            }
        ],
    )
    by_date, ok = cal_mod.get_nepse_index_history_for_range("2026-12-01", "2026-12-31")
    assert ok is True
    assert by_date["2026-12-18"]["percent_change"] == 0.01


def test_sync_nepse_indices_if_due_guards_holidays_time_and_once_per_day(monkeypatch):
    from zoneinfo import ZoneInfo

    npt = ZoneInfo("Asia/Kathmandu")
    monkeypatch.setattr(cal_mod, "database_configured", lambda: True)
    monkeypatch.setattr(
        cal_mod,
        "get_cached_holidays_for_ad_year",
        lambda yr: ({"2026-12-25": ["Christmas Day"]}, True),
    )

    sync_calls = []
    monkeypatch.setattr(
        cal_mod,
        "sync_nepse_indices",
        lambda size=20, limit=1: sync_calls.append((size, limit))
        or {"indices_checked": 17, "indices_saved": 17, "rows_saved": 17, "errors": []},
    )
    latest_date = {"value": "2026-12-22"}
    monkeypatch.setattr(
        cal_mod,
        "load_index_history",
        lambda idx, limit=1: [{"business_date": latest_date["value"]}]
        if latest_date["value"]
        else [],
    )

    # 1. Weekend (Sunday 2026-12-27) -> skipped
    r_weekend = cal_mod.sync_nepse_indices_if_due(now_npt=dt.datetime(2026, 12, 27, 15, 10, tzinfo=npt))
    assert r_weekend["skipped"] is True and r_weekend["reason"] == "weekend"

    # 2. Holiday (Friday 2026-12-25 Christmas) -> skipped
    r_holiday = cal_mod.sync_nepse_indices_if_due(now_npt=dt.datetime(2026, 12, 25, 15, 10, tzinfo=npt))
    assert r_holiday["skipped"] is True and r_holiday["reason"] == "holiday"

    # 3. Trading day before 3:05 PM NPT (Wednesday 2026-12-23 14:55) -> skipped
    r_early = cal_mod.sync_nepse_indices_if_due(now_npt=dt.datetime(2026, 12, 23, 14, 55, tzinfo=npt))
    assert r_early["skipped"] is True and r_early["reason"] == "before_market_close"

    # 3b. Manual Check Updates cutoff at 3:40 PM NPT -> 15:15 skipped, 15:40 allowed
    r_manual_early = cal_mod.sync_nepse_indices_if_due(
        now_npt=dt.datetime(2026, 12, 23, 15, 15, tzinfo=npt),
        after_close_time=(15, 40),
    )
    assert r_manual_early["skipped"] is True and r_manual_early["reason"] == "before_market_close"
    assert r_manual_early["eligible_after_npt"] == "15:40"

    # 4. Trading day after 3:05 PM NPT (Wednesday 2026-12-23 15:05) -> syncs 20 recent days
    r_sync = cal_mod.sync_nepse_indices_if_due(now_npt=dt.datetime(2026, 12, 23, 15, 5, tzinfo=npt))
    assert r_sync["synced"] is True and r_sync["rows_saved"] == 17
    assert sync_calls == [(20, 1)]

    # 5. Same day already synced -> skipped (once a day only)
    latest_date["value"] = "2026-12-23"
    r_dup = cal_mod.sync_nepse_indices_if_due(now_npt=dt.datetime(2026, 12, 23, 16, 0, tzinfo=npt))
    assert r_dup["skipped"] is True and r_dup["reason"] == "already_synced_today"
    assert len(sync_calls) == 1


def test_indices_cron_requires_secret_and_returns_result(monkeypatch):
    monkeypatch.setenv("CRON_SECRET", "idx-secret-999")

    unauth = client.post("/api/indices/cron")
    assert unauth.status_code == 401

    monkeypatch.setattr(
        index_mod,
        "sync_nepse_indices_if_due",
        lambda **kwargs: {"synced": True, "skipped": False, "rows_saved": 17},
    )
    ok = client.post(
        "/api/indices/cron",
        headers={"Authorization": "Bearer idx-secret-999"},
    )
    assert ok.status_code == 200
    assert ok.json()["synced"] is True
    assert ok.json()["rows_saved"] == 17
