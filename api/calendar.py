"""NEPSE Calendar service using nepalify (BS/AD) and nepse_data_api (official holidays)."""

from __future__ import annotations

import calendar as std_calendar
import logging
import threading
import time
from datetime import date, datetime, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from nepalify import ad_to_bs, bs_to_ad, to_devanagari
from nepalify.dates import BSDate, get_days_in_month
from nepalify.text.constants import (
    DAYS_ENGLISH,
    DAYS_NEPALI_SHORT,
    GREGORIAN_MONTHS_ENGLISH,
    GREGORIAN_MONTHS_NEPALI,
    MONTHS_ENGLISH,
    MONTHS_ENGLISH_SHORT,
    MONTHS_NEPALI,
)

from api.db import (
    create_nepse_client,
    database_configured,
    load_nepse_holidays,
    save_nepse_holidays,
)

logger = logging.getLogger("nepse.calendar")

NEPAL_TZ = ZoneInfo("Asia/Kathmandu")
MIN_BS_YEAR = 2000
MAX_BS_YEAR = 2100
MIN_AD_YEAR = 1944
MAX_AD_YEAR = 2043
HOLIDAY_CACHE_TTL_SECONDS = 6 * 3600
DB_HOLIDAY_TTL_CURRENT_SECONDS = 24 * 3600
DB_HOLIDAY_TTL_PAST_SECONDS = 30 * 24 * 3600
DB_ERROR_COOLDOWN_SECONDS = 60

_AD_MONTH_SHORT = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)

_holiday_cache_lock = threading.Lock()
_holiday_cache: dict[int, tuple[float, dict[str, list[str]]]] = {}
_db_retry_after = 0.0


def get_nepal_today_bs() -> tuple[int, int, int, str]:
    """Return today's date in Nepal Standard Time as (year_bs, month_bs, day_bs, ad_iso)."""
    now_npt = datetime.now(NEPAL_TZ).date()
    year_bs, month_bs, day_bs = ad_to_bs(now_npt.year, now_npt.month, now_npt.day)
    return year_bs, month_bs, day_bs, now_npt.isoformat()


def _parse_holiday_list(raw: Any) -> dict[str, list[str]]:
    """Normalize nepse_data_api holiday list rows into {ad_iso: [description, ...]}."""
    by_date: dict[str, list[str]] = {}
    if not isinstance(raw, list):
        return by_date

    for item in raw:
        if not isinstance(item, dict):
            continue
        raw_date = str(item.get("holidayDate") or "").strip()
        if not raw_date:
            continue
        date_key = raw_date[:10]
        desc = str(item.get("holidayDescription") or "NEPSE Holiday").strip()
        existing = by_date.setdefault(date_key, [])
        if desc and desc not in existing:
            existing.append(desc)
    return by_date


def _fetch_live_nepse_holidays(ad_year: int) -> list[dict[str, Any]] | None:
    """Fetch raw holiday rows for one AD year from NEPSE API with a bounded timeout."""
    try:
        nepse = create_nepse_client(timeout=(5.0, 10.0))
        raw = nepse.get_holiday_list(year=ad_year)
        if not isinstance(raw, list):
            return None
        return raw
    except Exception as exc:
        logger.warning("Failed to fetch NEPSE holidays for AD %s: %s", ad_year, exc)
        return None


def _cache_holidays(ad_year: int, now_mono: float, parsed: dict[str, list[str]]) -> None:
    with _holiday_cache_lock:
        _holiday_cache[ad_year] = (now_mono, parsed)


def get_cached_holidays_for_ad_year(ad_year: int) -> tuple[dict[str, list[str]], bool]:
    """Return NEPSE holidays from memory or Neon DB only (never calls live NEPSE)."""
    global _db_retry_after
    now_mono = time.monotonic()
    with _holiday_cache_lock:
        cached = _holiday_cache.get(ad_year)
        if cached and (now_mono - cached[0]) < HOLIDAY_CACHE_TTL_SECONDS:
            return cached[1], True
        should_try_db = database_configured() and now_mono >= _db_retry_after

    if should_try_db:
        try:
            db_holidays, db_synced_at = load_nepse_holidays(ad_year)
            if db_synced_at is not None:
                _cache_holidays(ad_year, now_mono, db_holidays)
                return db_holidays, True
        except Exception as exc:
            logger.warning("Failed to load NEPSE holidays from DB for AD %s: %s", ad_year, exc)
            with _holiday_cache_lock:
                _db_retry_after = time.monotonic() + DB_ERROR_COOLDOWN_SECONDS

    with _holiday_cache_lock:
        stale = _holiday_cache.get(ad_year)
        if stale:
            return stale[1], True
    return {}, False


def fetch_nepse_holidays_for_ad_year(ad_year: int) -> tuple[dict[str, list[str]], bool]:
    """Load NEPSE holidays DB-first, backfilling/refreshing from NEPSE when missing or stale."""
    global _db_retry_after
    now_mono = time.monotonic()
    with _holiday_cache_lock:
        cached = _holiday_cache.get(ad_year)
        if cached and (now_mono - cached[0]) < HOLIDAY_CACHE_TTL_SECONDS:
            return cached[1], True
        should_try_db = database_configured() and now_mono >= _db_retry_after

    db_holidays: dict[str, list[str]] = {}
    db_synced_at: datetime | None = None
    db_available = False

    if should_try_db:
        try:
            db_holidays, db_synced_at = load_nepse_holidays(ad_year)
            db_available = True
        except Exception as exc:
            logger.warning("Failed to load NEPSE holidays from DB for AD %s: %s", ad_year, exc)
            with _holiday_cache_lock:
                _db_retry_after = time.monotonic() + DB_ERROR_COOLDOWN_SECONDS

    if db_available and db_synced_at is not None:
        current_npt_year = datetime.now(NEPAL_TZ).year
        db_ttl = (
            DB_HOLIDAY_TTL_PAST_SECONDS
            if ad_year < current_npt_year
            else DB_HOLIDAY_TTL_CURRENT_SECONDS
        )
        age_seconds = (datetime.now(timezone.utc) - db_synced_at).total_seconds()
        if age_seconds < db_ttl:
            _cache_holidays(ad_year, now_mono, db_holidays)
            return db_holidays, True

    raw = _fetch_live_nepse_holidays(ad_year)
    if raw is not None:
        parsed = _parse_holiday_list(raw)
        if db_available:
            try:
                save_nepse_holidays(ad_year, raw)
            except Exception as exc:
                logger.warning("Failed to persist NEPSE holidays for AD %s: %s", ad_year, exc)
        _cache_holidays(ad_year, now_mono, parsed)
        return parsed, True

    if db_available and db_synced_at is not None:
        _cache_holidays(ad_year, now_mono, db_holidays)
        return db_holidays, True

    with _holiday_cache_lock:
        stale = _holiday_cache.get(ad_year)
        if stale:
            return stale[1], True
    return {}, False


def clear_holiday_cache() -> None:
    """Clear the in-memory NEPSE holiday cache (used in tests)."""
    global _db_retry_after
    with _holiday_cache_lock:
        _holiday_cache.clear()
        _db_retry_after = 0.0


def _format_month_span(
    start_date: tuple[int, int, int],
    end_date: tuple[int, int, int],
    month_names: tuple[str, ...] | list[str],
    format_year: Callable[[int], str] = str,
) -> str:
    sy, sm, _ = start_date
    ey, em, _ = end_date
    s_mon = month_names[sm - 1]
    e_mon = month_names[em - 1]
    if sy == ey and sm == em:
        return f"{s_mon} {format_year(sy)}"
    if sy == ey:
        return f"{s_mon} - {e_mon} {format_year(sy)}"
    return f"{s_mon} {format_year(sy)} - {e_mon} {format_year(ey)}"


def _get_bs_month_coords(
    year_bs: int, month_bs: int
) -> tuple[int, int, list[tuple[int, int, int, int, int, int, int]]]:
    days_in_month = get_days_in_month(year_bs, month_bs)
    start_weekday = BSDate(year_bs, month_bs, 1).weekday()  # 0=Sun .. 6=Sat
    coords: list[tuple[int, int, int, int, int, int, int]] = []
    for day_bs in range(1, days_in_month + 1):
        weekday = BSDate(year_bs, month_bs, day_bs).weekday()
        y_ad, m_ad, d_ad = bs_to_ad(year_bs, month_bs, day_bs)
        coords.append((year_bs, month_bs, day_bs, y_ad, m_ad, d_ad, weekday))
    return days_in_month, start_weekday, coords


def _get_ad_month_coords(
    year_ad: int, month_ad: int
) -> tuple[int, int, list[tuple[int, int, int, int, int, int, int]]]:
    days_in_month = std_calendar.monthrange(year_ad, month_ad)[1]
    start_weekday = (date(year_ad, month_ad, 1).weekday() + 1) % 7  # 0=Sun .. 6=Sat
    coords: list[tuple[int, int, int, int, int, int, int]] = []
    for day_ad in range(1, days_in_month + 1):
        weekday = (date(year_ad, month_ad, day_ad).weekday() + 1) % 7
        y_bs, m_bs, d_bs = ad_to_bs(year_ad, month_ad, day_ad)
        coords.append((y_bs, m_bs, d_bs, year_ad, month_ad, day_ad, weekday))
    return days_in_month, start_weekday, coords


def build_calendar_month(
    year_bs: int | None = None,
    month_bs: int | None = None,
    mode: str = "bs",
    year: int | None = None,
    month: int | None = None,
) -> dict[str, Any]:
    """Build a BS- or AD-primary NEPSE calendar payload for the requested month."""
    cal_mode = (mode or "bs").strip().lower()
    if cal_mode not in ("bs", "ad"):
        raise ValueError("Calendar mode must be 'bs' or 'ad'.")

    today_y_bs, today_m_bs, today_d_bs, today_ad_iso = get_nepal_today_bs()
    today_y_ad, today_m_ad, today_d_ad = (int(part) for part in today_ad_iso.split("-"))

    raw_year = year if year is not None else year_bs
    raw_month = month if month is not None else month_bs

    if cal_mode == "bs":
        target_year = today_y_bs if raw_year is None else raw_year
        target_month = today_m_bs if raw_month is None else raw_month
        if not (MIN_BS_YEAR <= target_year <= MAX_BS_YEAR):
            raise ValueError(f"BS year must be between {MIN_BS_YEAR} and {MAX_BS_YEAR}.")
        if not (1 <= target_month <= 12):
            raise ValueError("BS month must be between 1 and 12.")
        days_in_month, start_weekday, day_coords = _get_bs_month_coords(
            target_year, target_month
        )
        month_name_en = MONTHS_ENGLISH[target_month - 1]
        month_name_np = MONTHS_NEPALI[target_month - 1]
    else:
        target_year = today_y_ad if raw_year is None else raw_year
        target_month = today_m_ad if raw_month is None else raw_month
        if not (MIN_AD_YEAR <= target_year <= MAX_AD_YEAR):
            raise ValueError(f"AD year must be between {MIN_AD_YEAR} and {MAX_AD_YEAR}.")
        if not (1 <= target_month <= 12):
            raise ValueError("AD month must be between 1 and 12.")
        days_in_month, start_weekday, day_coords = _get_ad_month_coords(
            target_year, target_month
        )
        month_name_en = GREGORIAN_MONTHS_ENGLISH[target_month - 1]
        month_name_np = GREGORIAN_MONTHS_NEPALI[target_month - 1]

    ad_years = sorted({coord[3] for coord in day_coords})
    holidays_by_ad: dict[str, list[str]] = {}
    holidays_available = True
    for ad_yr in ad_years:
        year_holidays, ok = fetch_nepse_holidays_for_ad_year(ad_yr)
        if not ok:
            holidays_available = False
        holidays_by_ad.update(year_holidays)

    first = day_coords[0]
    last = day_coords[-1]
    ad_span = _format_month_span(first[3:6], last[3:6], _AD_MONTH_SHORT)
    bs_span = _format_month_span(first[0:3], last[0:3], MONTHS_ENGLISH)
    bs_span_np = _format_month_span(
        first[0:3],
        last[0:3],
        MONTHS_NEPALI,
        format_year=lambda yr: to_devanagari(str(yr)),
    )

    prev_year, prev_month = (
        (target_year - 1, 12) if target_month == 1 else (target_year, target_month - 1)
    )
    next_year, next_month = (
        (target_year + 1, 1) if target_month == 12 else (target_year, target_month + 1)
    )

    days: list[dict[str, Any]] = []
    holiday_items: list[dict[str, Any]] = []
    trading_days = 0
    weekend_days = 0
    public_holidays = 0

    for y_bs, m_bs, d_bs, y_ad, m_ad, d_ad, weekday in day_coords:
        ad_iso = f"{y_ad:04d}-{m_ad:02d}-{d_ad:02d}"
        bs_iso = f"{y_bs:04d}-{m_bs:02d}-{d_bs:02d}"
        day_bs_np = to_devanagari(str(d_bs))
        bs_month_en = MONTHS_ENGLISH[m_bs - 1]
        bs_month_np = MONTHS_NEPALI[m_bs - 1]

        # Weekend is Saturday (6) and Sunday (0).
        is_weekend = weekday in (0, 6)
        holiday_names = holidays_by_ad.get(ad_iso, [])
        holiday_name = " / ".join(holiday_names) if holiday_names else None
        is_holiday = is_weekend or bool(holiday_name)
        is_market_open = not is_holiday
        is_today = (y_ad, m_ad, d_ad) == (today_y_ad, today_m_ad, today_d_ad)
        is_past = (y_ad, m_ad, d_ad) < (today_y_ad, today_m_ad, today_d_ad)

        if is_market_open:
            trading_days += 1
        if is_weekend:
            weekend_days += 1
        if holiday_name:
            public_holidays += 1
            holiday_items.append(
                {
                    "day_bs": d_bs,
                    "day_bs_np": day_bs_np,
                    "bs_date": bs_iso,
                    "bs_label": f"{bs_month_en} {d_bs}",
                    "bs_label_np": f"{bs_month_np} {day_bs_np}",
                    "day_ad": d_ad,
                    "ad_date": ad_iso,
                    "ad_label": f"{_AD_MONTH_SHORT[m_ad - 1]} {d_ad}",
                    "weekday_en": DAYS_ENGLISH[weekday],
                    "name": holiday_name,
                    "is_weekend": is_weekend,
                }
            )

        days.append(
            {
                "day_bs": d_bs,
                "day_bs_np": day_bs_np,
                "month_bs": m_bs,
                "month_bs_short": MONTHS_ENGLISH_SHORT[m_bs - 1],
                "month_bs_name_en": bs_month_en,
                "month_bs_name_np": bs_month_np,
                "year_bs": y_bs,
                "year_bs_np": to_devanagari(str(y_bs)),
                "bs_date": bs_iso,
                "ad_date": ad_iso,
                "day_ad": d_ad,
                "month_ad": m_ad,
                "month_ad_short": _AD_MONTH_SHORT[m_ad - 1],
                "month_ad_name": GREGORIAN_MONTHS_ENGLISH[m_ad - 1],
                "year_ad": y_ad,
                "weekday": weekday,
                "weekday_en": DAYS_ENGLISH[weekday],
                "weekday_np_short": DAYS_NEPALI_SHORT[weekday],
                "is_weekend": is_weekend,
                "is_holiday": is_holiday,
                "holiday_name": holiday_name,
                "is_market_open": is_market_open,
                "is_today": is_today,
                "is_past": is_past,
            }
        )

    year_np = to_devanagari(str(target_year))
    prev_payload = {"year": prev_year, "month": prev_month}
    next_payload = {"year": next_year, "month": next_month}
    if cal_mode == "bs":
        prev_payload.update({"year_bs": prev_year, "month_bs": prev_month})
        next_payload.update({"year_bs": next_year, "month_bs": next_month})

    return {
        "mode": cal_mode,
        "year": target_year,
        "year_np": year_np,
        "month": target_month,
        "year_bs": target_year if cal_mode == "bs" else None,
        "year_bs_np": year_np if cal_mode == "bs" else None,
        "month_bs": target_month if cal_mode == "bs" else None,
        "year_ad": target_year if cal_mode == "ad" else None,
        "month_ad": target_month if cal_mode == "ad" else None,
        "month_name_en": month_name_en,
        "month_name_np": month_name_np,
        "ad_span": ad_span,
        "bs_span": bs_span,
        "bs_span_np": bs_span_np,
        "span_label": ad_span if cal_mode == "bs" else f"{bs_span} BS",
        "days_in_month": days_in_month,
        "start_weekday": start_weekday,
        "prev_month": prev_payload,
        "next_month": next_payload,
        "today": {
            "year_bs": today_y_bs,
            "year_bs_np": to_devanagari(str(today_y_bs)),
            "month_bs": today_m_bs,
            "month_name_en": MONTHS_ENGLISH[today_m_bs - 1],
            "month_name_np": MONTHS_NEPALI[today_m_bs - 1],
            "day_bs": today_d_bs,
            "day_bs_np": to_devanagari(str(today_d_bs)),
            "bs_date": f"{today_y_bs:04d}-{today_m_bs:02d}-{today_d_bs:02d}",
            "year_ad": today_y_ad,
            "month_ad": today_m_ad,
            "day_ad": today_d_ad,
            "ad_date": today_ad_iso,
        },
        "holidays_available": holidays_available,
        "summary": {
            "total_days": days_in_month,
            "trading_days": trading_days,
            "weekend_days": weekend_days,
            "public_holidays": public_holidays,
        },
        "holidays": holiday_items,
        "days": days,
    }
