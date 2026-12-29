"""NEPSE Calendar service using nepalify (BS/AD) and nepse_data_api (official holidays)."""

from __future__ import annotations

import calendar as std_calendar
import logging
import threading
import time
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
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
    load_index_history,
    load_nepse_holidays,
    save_nepse_holidays,
    sync_nepse_indices,
)

logger = logging.getLogger("nepse.calendar")

NEPAL_TZ = ZoneInfo("Asia/Kathmandu")
NEPSE_MAIN_INDEX_ID = 58
MIN_BS_YEAR = 2083
MAX_BS_YEAR = 2100
MIN_AD_YEAR = 2026
MAX_AD_YEAR = 2043
HOLIDAY_CACHE_TTL_SECONDS = 6 * 3600
INDEX_HISTORY_CACHE_TTL_SECONDS = 5 * 60
DB_HOLIDAY_TTL_CURRENT_SECONDS = 24 * 3600
DB_HOLIDAY_TTL_PAST_SECONDS = 30 * 24 * 3600
DB_ERROR_COOLDOWN_SECONDS = 60

_index_cache_lock = threading.Lock()
_index_cache: dict[tuple[str, str], tuple[float, dict[str, dict[str, Any]]]] = {}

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
    """Clear the in-memory NEPSE holiday and index history caches (used in tests)."""
    global _db_retry_after
    with _holiday_cache_lock:
        _holiday_cache.clear()
        _db_retry_after = 0.0
    with _index_cache_lock:
        _index_cache.clear()


def clear_index_history_cache() -> None:
    """Clear only the in-memory NEPSE index history cache."""
    with _index_cache_lock:
        _index_cache.clear()


def is_nepse_trading_day(
    target_date: date | None = None,
    *,
    use_live_holidays: bool = False,
) -> tuple[bool, str]:
    """Return (is_open, reason) for target_date in NPT (Sat/Sun + NEPSE holidays closed)."""
    day = target_date or datetime.now(NEPAL_TZ).date()
    if day.weekday() in (5, 6):  # Saturday (5) or Sunday (6)
        return False, "weekend"
    holidays = (
        fetch_nepse_holidays_for_ad_year(day.year)[0]
        if use_live_holidays
        else get_cached_holidays_for_ad_year(day.year)[0]
    )
    if day.isoformat() in holidays:
        return False, "holiday"
    return True, "trading_day"


def sync_nepse_indices_if_due(
    *,
    now_npt: datetime | None = None,
    force: bool = False,
    require_after_close: bool = True,
    after_close_time: tuple[int, int] = (15, 5),
    size: int = 20,
    limit: int = 1,
    use_live_holidays: bool = False,
) -> dict[str, Any]:
    """Sync recent NEPSE index OHLCV rows once per trading day after the cutoff NPT time.

    Fetching the latest ~20 trading days automatically backfills any missed days.
    """
    now = now_npt.astimezone(NEPAL_TZ) if now_npt is not None else datetime.now(NEPAL_TZ)
    today_date = now.date()
    today_iso = today_date.isoformat()

    if not database_configured():
        raise RuntimeError("DATABASE_URL is not configured.")

    if not force:
        is_open, reason = is_nepse_trading_day(
            today_date, use_live_holidays=use_live_holidays
        )
        if not is_open:
            return {
                "synced": False,
                "skipped": True,
                "reason": reason,
                "date": today_iso,
            }
        if require_after_close and (now.hour, now.minute) < after_close_time:
            return {
                "synced": False,
                "skipped": True,
                "reason": "before_market_close",
                "date": today_iso,
                "eligible_after_npt": f"{after_close_time[0]:02d}:{after_close_time[1]:02d}",
            }
        latest_rows = load_index_history(NEPSE_MAIN_INDEX_ID, limit=1)
        latest_date = str(latest_rows[0]["business_date"]) if latest_rows else None
        if latest_date and latest_date >= today_iso:
            return {
                "synced": False,
                "skipped": True,
                "reason": "already_synced_today",
                "date": today_iso,
                "latest_date": latest_date,
            }

    summary = sync_nepse_indices(size=size, limit=limit)
    if summary.get("rows_saved", 0) > 0:
        clear_index_history_cache()
    return {
        "synced": True,
        "skipped": False,
        "date": today_iso,
        **summary,
    }


def get_nepse_index_history_for_range(
    start_date: str, end_date: str
) -> tuple[dict[str, dict[str, Any]], bool]:
    """Load daily NEPSE Index (id=58) OHLCV rows from Neon for [start_date, end_date]."""
    global _db_retry_after
    key = (start_date, end_date)
    now_mono = time.monotonic()
    with _index_cache_lock:
        cached = _index_cache.get(key)
        if cached and (now_mono - cached[0]) < INDEX_HISTORY_CACHE_TTL_SECONDS:
            return cached[1], True
    with _holiday_cache_lock:
        should_try_db = database_configured() and now_mono >= _db_retry_after

    if not should_try_db:
        return {}, False

    try:
        rows = load_index_history(
            NEPSE_MAIN_INDEX_ID,
            start_date=start_date,
            end_date=end_date,
            limit=60,
        )
    except Exception as exc:
        logger.warning(
            "Failed to load NEPSE index history from DB for %s..%s: %s",
            start_date,
            end_date,
            exc,
        )
        with _holiday_cache_lock:
            _db_retry_after = time.monotonic() + DB_ERROR_COOLDOWN_SECONDS
        return {}, False

    by_date: dict[str, dict[str, Any]] = {}
    for row in rows:
        bdate = row.get("business_date")
        if not bdate:
            continue
        close_val = row.get("close")
        change_val = row.get("change")
        pct_val = row.get("percent_change")
        if close_val is not None and change_val is not None:
            prev_close = close_val - change_val
            if prev_close:
                pct_val = float(
                    (
                        Decimal(str(change_val))
                        / Decimal(str(prev_close))
                        * Decimal("100")
                    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                )
        by_date[str(bdate)] = {
            "open": row.get("open"),
            "high": row.get("high"),
            "low": row.get("low"),
            "close": close_val,
            "change": change_val,
            "percent_change": pct_val,
            "turnover_value": row.get("turnover_value"),
            "volume": row.get("volume"),
            "transactions": row.get("transactions"),
        }

    with _index_cache_lock:
        _index_cache[key] = (now_mono, by_date)
    return by_date, True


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
    start_ad_iso = f"{first[3]:04d}-{first[4]:02d}-{first[5]:02d}"
    end_ad_iso = f"{last[3]:04d}-{last[4]:02d}-{last[5]:02d}"
    index_by_ad, nepse_index_available = get_nepse_index_history_for_range(
        start_ad_iso, end_ad_iso
    )
    ad_span = _format_month_span(first[3:6], last[3:6], _AD_MONTH_SHORT)
    bs_span = _format_month_span(first[0:3], last[0:3], MONTHS_ENGLISH)
    bs_span_np = _format_month_span(
        first[0:3],
        last[0:3],
        MONTHS_NEPALI,
        format_year=lambda yr: to_devanagari(str(yr)),
    )

    min_year = MIN_BS_YEAR if cal_mode == "bs" else MIN_AD_YEAR
    max_year = MAX_BS_YEAR if cal_mode == "bs" else MAX_AD_YEAR

    prev_payload: dict[str, int] | None
    if target_year <= min_year and target_month == 1:
        prev_payload = None
    else:
        prev_year, prev_month = (
            (target_year - 1, 12) if target_month == 1 else (target_year, target_month - 1)
        )
        prev_payload = {"year": prev_year, "month": prev_month}
        if cal_mode == "bs":
            prev_payload.update({"year_bs": prev_year, "month_bs": prev_month})

    next_payload: dict[str, int] | None
    if target_year >= max_year and target_month == 12:
        next_payload = None
    else:
        next_year, next_month = (
            (target_year + 1, 1) if target_month == 12 else (target_year, target_month + 1)
        )
        next_payload = {"year": next_year, "month": next_month}
        if cal_mode == "bs":
            next_payload.update({"year_bs": next_year, "month_bs": next_month})

    days: list[dict[str, Any]] = []
    holiday_items: list[dict[str, Any]] = []
    trading_days = 0
    weekend_days = 0
    public_holidays = 0
    up_days = 0
    down_days = 0
    flat_days = 0
    month_nepse_points: list[dict[str, Any]] = []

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
        nepse_data = index_by_ad.get(ad_iso)

        if nepse_data is not None:
            month_nepse_points.append(nepse_data)
            chg = nepse_data.get("change")
            pct = nepse_data.get("percent_change")
            signal = chg if chg is not None else pct
            if signal is not None:
                if signal > 0:
                    up_days += 1
                elif signal < 0:
                    down_days += 1
                else:
                    flat_days += 1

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
                "nepse": nepse_data,
            }
        )

    month_change: float | None = None
    month_percent_change: float | None = None
    if month_nepse_points:
        first_pt = month_nepse_points[0]
        last_pt = month_nepse_points[-1]
        first_close = first_pt.get("close")
        first_change = first_pt.get("change")
        last_close = last_pt.get("close")
        if first_close is not None and first_change is not None and last_close is not None:
            base = first_close - first_change
            month_change = round(last_close - base, 2)
            if base:
                month_percent_change = round((month_change / base) * 100.0, 2)
        else:
            changes = [
                pt["change"] for pt in month_nepse_points if pt.get("change") is not None
            ]
            if changes:
                month_change = round(sum(changes), 2)

    year_np = to_devanagari(str(target_year))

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
        "nepse_index_available": nepse_index_available,
        "summary": {
            "total_days": days_in_month,
            "trading_days": trading_days,
            "weekend_days": weekend_days,
            "public_holidays": public_holidays,
            "up_days": up_days,
            "down_days": down_days,
            "flat_days": flat_days,
            "month_change": month_change,
            "month_percent_change": month_percent_change,
        },
        "holidays": holiday_items,
        "days": days,
    }
