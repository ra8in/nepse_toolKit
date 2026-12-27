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
