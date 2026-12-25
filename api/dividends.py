"""Latest NEPSE dividends fetcher, parser, Neon persistence, and reload cooldown."""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any

import aiohttp
from nepalify import bs_to_ad
from nepse_data_api import Nepse
from api.cache import UpstashSnapshotCache
from api.db import (
    _positive_decimal,
    database_configured,
    get_reload_cooldown_remaining,
    load_dividend_snapshot,
    reserve_reload_slot,
    resolve_face_value,
    save_dividend_snapshot,
)

logger = logging.getLogger("nepse.dividends")
RELOAD_COOLDOWN_SECONDS = 180  # 3 minutes cooldown between live NEPSE reloads
DEFAULT_BATCH_SIZE = 25
MAX_STORED_ITEMS = 600

_SYMBOL_IN_HEADLINE_RE = re.compile(r"\[([A-Za-z]+)\]\s*$")
_ALPHA_SYMBOL_RE = re.compile(r"^[A-Za-z]+$")
_FY_RE = re.compile(r"Fiscal\s*Year\s*:\s*([0-9]{4}\s*[-/_]\s*[0-9]{2,4})", re.IGNORECASE)
_HEADLINE_FY_RE = re.compile(
    r"(?:FY|F\.?Y\.?)\s*[-:/]?\s*([0-9]{2,4}\s*[-/_]\s*[0-9]{2,4})|\b(8[0-9]\s*[-/_]\s*8[0-9])\b",
    re.IGNORECASE,
)
_BOOK_CLOSE_RE = re.compile(
    r"Book\s*Close\s*Date\s*:\s*([0-9]{1,2}/[0-9]{1,2}/[0-9]{4}|[0-9]{4}[-/][0-9]{1,2}[-/][0-9]{1,2})",
    re.IGNORECASE,
)
_ANY_DATE_RE = re.compile(
    r"(\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}/\d{1,2}/\d{4})"
)
_BC_OR_AGM_HEADLINE_RE = re.compile(r"book\s*clos(?:e|ure)|agm", re.IGNORECASE)
_CASH_RE = re.compile(r"Cash\s*Dividend\s*:\s*([0-9]+(?:\.[0-9]+)?)\s*%?", re.IGNORECASE)
_BONUS_RE = re.compile(r"Bonus\s*Shares?\s*:\s*([0-9]+(?:\.[0-9]+)?)\s*%?", re.IGNORECASE)
_RIGHT_RE = re.compile(r"Right\s*Shares?\s*:\s*([0-9]+(?:\.[0-9]+)?)\s*%?", re.IGNORECASE)
_PER_SHARE_RE = re.compile(
    r"\(?\s*(?:NPR|Rs\.?|रू\.?)?\s*(\d+(?:\.\d+)?)\s*(?:/-\s*)?(?:per\s+(?:equity\s+)?share)\s*\)?",
    re.IGNORECASE,
)
_ZERO_DIVIDEND_TEXT_RE = re.compile(
    r"\b(?:"
    r"dividend\s+declaration|"
    r"(?:no|nil|zero)\s+(?:(?:cash|bonus)\s+)?(?:dividends?|bonus(?:\s+shares?)?)|"
    r"not\s+(?:to\s+)?(?:recommend(?:ing)?|declar(?:e|ing)|propos(?:e|ing)|distribut(?:e|ing)|giv(?:e|ing))\s+"
    r"(?:(?:any|the|a)\s+)?(?:(?:cash|bonus)\s+)?dividends?|"
    r"dividends?\s+not\s+(?:recommended|declared|proposed|distributed|given)|"
    r"(?<![\d.])0+(?:\.0+)?\s*%\s*(?:(?:cash|bonus)\s+)?(?:dividends?|bonus(?:\s+shares?)?|cash)"
    r")\b",
    re.IGNORECASE,
)
_NON_DECLARATION_DIVIDEND_RE = re.compile(
    r"\b(?:unclaimed|deposited|warrant)\b",
    re.IGNORECASE,
)
_TEXT_CASH_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%\s*(?:cash|नगद)", re.IGNORECASE)
_TEXT_BONUS_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%\s*(?:bonus|बोनस)", re.IGNORECASE)
_TEXT_RIGHT_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%\s*(?:right|हकप्रद)", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _utc_future_iso(seconds: int) -> str:
    """Return UTC ISO-8601 timestamp `seconds` in the future."""
    return (
        (datetime.now(timezone.utc) + timedelta(seconds=max(0, int(seconds))))
        .replace(microsecond=0)
        .isoformat()
    )


def _strip_html(raw: str | None) -> str:
    """Remove HTML tags and collapse whitespace cleanly."""
    if not raw:
        return ""
    text = _HTML_TAG_RE.sub(" ", raw)
    return re.sub(r"[ \t]+", " ", text).strip()


def _split_datetime(raw: str | None) -> tuple[str | None, str | None]:
    """Return (YYYY-MM-DD, HH:MM) from a NEPSE ISO timestamp."""
    if not raw:
        return None, None
    val = str(raw).strip()
    if not val:
        return None, None
    date_part = val.split("T", 1)[0]
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_part):
        date_part = _normalize_ad_or_bs_date(date_part) or date_part
    time_part = None
    if "T" in val:
        hhmm = val.split("T", 1)[1][:5]
        if re.match(r"^\d{2}:\d{2}$", hhmm) and hhmm != "00:00":
            time_part = hhmm
    return date_part, time_part


def _normalize_ad_or_bs_date(raw: str | None) -> str | None:
    """Parse AD or BS (207x/208x/209x) date strings into Gregorian YYYY-MM-DD."""
    if not raw:
        return None
    clean = str(raw).strip().split("T", 1)[0]
    if not clean:
        return None

    y: int | None = None
    m: int | None = None
    d: int | None = None

    m_ymd = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$", clean)
    if m_ymd:
        y, m, d = int(m_ymd.group(1)), int(m_ymd.group(2)), int(m_ymd.group(3))
    else:
        m_mdy = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", clean)
        if m_mdy:
            m, d, y = int(m_mdy.group(1)), int(m_mdy.group(2)), int(m_mdy.group(3))

    if y is None or m is None or d is None:
        return None

    # Bikram Sambat years (2070-2099) convert to Gregorian AD via nepalify
    if 2070 <= y <= 2099:
        try:
            ad_y, ad_m, ad_d = bs_to_ad(y, m, d)
            return date(ad_y, ad_m, ad_d).isoformat()
        except Exception:
            return None

    try:
        return date(y, m, d).isoformat()
    except Exception:
        return None


def parse_and_validate_book_close(
    bc_raw: str | None, ann_date_str: str | None
) -> str | None:
    """Parse book close date (AD or BS) and reject dates older than announcement date."""
    bc_iso = _normalize_ad_or_bs_date(bc_raw)
    if not bc_iso:
        return None
    if ann_date_str:
        ann_iso = _normalize_ad_or_bs_date(ann_date_str)
        if ann_iso and bc_iso < ann_iso:
            return None
    return bc_iso


def calculate_last_trading_day(book_close_str: str | None) -> str | None:
    """Return last NEPSE trading day (Sun-Thu) before book close date as YYYY-MM-DD."""
    if not book_close_str:
        return None
    clean = str(book_close_str).strip().split("T", 1)[0]
    try:
        bc_date = date.fromisoformat(clean)
    except ValueError:
        return None

    prev = bc_date - timedelta(days=1)
    while prev.weekday() in (4, 5):  # Friday (4) and Saturday (5) are closed on NEPSE
        prev -= timedelta(days=1)
    return prev.isoformat()


def _normalize_fy(raw: str | None) -> str | None:
    """Normalize fiscal year like '2082/83', '82-83', or '2082_83' cleanly to '2082-2083'."""
    if not raw:
        return None
    cleaned = raw.strip().replace("/", "-").replace("_", "-")
    parts = [p.strip() for p in cleaned.split("-") if p.strip()]
    if len(parts) == 2:
        if len(parts[0]) == 2:
            parts[0] = "20" + parts[0]
        if len(parts[1]) == 2 and len(parts[0]) == 4:
            parts[1] = parts[0][:2] + parts[1]
    return "-".join(parts) if parts else cleaned


def _extract_fy(headline: str, body: str) -> str | None:
    """Extract fiscal year from body or headline."""
    m = _FY_RE.search(body)
    if m:
        return _normalize_fy(m.group(1))
    m_hl = _HEADLINE_FY_RE.search(f"{headline} {body}")
    if m_hl:
        return _normalize_fy(m_hl.group(1) or m_hl.group(2))
    return None


def _extract_bc_raw_from_news(cn: dict[str, Any]) -> str | None:
    """Extract raw book close date string from structured notice or headline/body text."""
    bc = cn.get("bookCloseNotice") or {}
    agm = cn.get("agmNotice") or {}
    bc_raw = bc.get("rightBookCloseDate") or bc.get("bookCloseDate") or agm.get("bookCloseDate")
    if bc_raw:
        return str(bc_raw)

    headline = str(cn.get("newsHeadline") or "")
    body = _strip_html(cn.get("newsBody"))
    bc_m = _BOOK_CLOSE_RE.search(body)
    if bc_m:
        return bc_m.group(1)
    if _BC_OR_AGM_HEADLINE_RE.search(headline):
        dt_m = _ANY_DATE_RE.search(f"{headline} {body}")
        if dt_m:
            return dt_m.group(1)
    return None


def resolve_book_close_from_news(
    records: list[dict[str, Any]],
    news_entries: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Attach cycle-matched book_close_date from company_news/disclosures when missing."""
    if not records or not news_entries:
        return records

    for rec in records:
        if rec.get("book_close_date"):
            continue
        ann_str = rec.get("announcement_date")
        try:
            ann_d = date.fromisoformat(ann_str) if ann_str else None
        except ValueError:
            ann_d = None

        rec_sym = str(rec.get("symbol") or "").upper()
        for entry in news_entries:
            cn = entry.get("companyNews") if "companyNews" in entry else entry
            if not isinstance(cn, dict):
                continue

            # When scanning global disclosure feed, match the same symbol
            sec = cn.get("security") or {}
            entry_sym = str(sec.get("symbol") or "").strip().upper()
            if not entry_sym:
                hl_m = _SYMBOL_IN_HEADLINE_RE.search(str(cn.get("newsHeadline") or ""))
                if hl_m:
                    entry_sym = hl_m.group(1).upper()
            if entry_sym and rec_sym and entry_sym != rec_sym:
                continue

            news_date_str, _ = _split_datetime(cn.get("addedDate"))
            if news_date_str and ann_d:
                try:
                    news_d = date.fromisoformat(news_date_str)
                    if news_d < ann_d - timedelta(days=5) or news_d > ann_d + timedelta(days=120):
                        continue
                except ValueError:
                    pass

            bc_raw = _extract_bc_raw_from_news(cn)
            if not bc_raw:
                continue

            valid_bc = parse_and_validate_book_close(bc_raw, ann_str)
            if valid_bc:
                rec["book_close_date"] = valid_bc
                _enrich_timing_and_ltp(rec)
                break

    return records


def _to_float(value: Any) -> float:
    """Convert nullable numeric values to float preserving full precision."""
    if value is None or value == "":
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _extract_amounts_from_text(
    text: str,
) -> tuple[float, float, float, bool]:
    """Extract (bonus_pct, cash_val, right_pct, cash_is_per_share) from NEPSE notice text."""
    bonus = 0.0
    cash = 0.0
    right = 0.0
    cash_is_per_share = False

    m_per_share = _PER_SHARE_RE.search(text)
    if m_per_share:
        cash = _to_float(m_per_share.group(1))
        cash_is_per_share = cash > 0
    else:
        m_cash = _TEXT_CASH_PCT_RE.search(text)
        if m_cash:
            cash = _to_float(m_cash.group(1))

    m_bonus = _TEXT_BONUS_PCT_RE.search(text)
    if m_bonus:
        bonus = _to_float(m_bonus.group(1))

    m_right = _TEXT_RIGHT_PCT_RE.search(text)
    if m_right:
        right = _to_float(m_right.group(1))

    return bonus, cash, right, cash_is_per_share


def _is_explicit_zero_dividend_disclosure(
    combined: str,
    bonus_m: re.Match[str] | None,
    cash_m: re.Match[str] | None,
) -> bool:
    """Allow 0/0 disclosures only when the notice explicitly declares a dividend (not plain AGMs/unclaimed)."""
    if _NON_DECLARATION_DIVIDEND_RE.search(combined):
        return False
    return bool(bonus_m or cash_m or _ZERO_DIVIDEND_TEXT_RE.search(combined))


def _extract_notice_rates(
    headline: str,
    body: str,
    bonus: float = 0.0,
    cash: float = 0.0,
    right: float = 0.0,
) -> tuple[float, float, float, bool, bool]:
    """Extract dividend/right rates and report whether text matches explicit dividend wording."""
    combined = f"{headline}\n{body}"
    bonus_m = _BONUS_RE.search(body)
    cash_m = _CASH_RE.search(body)
    right_m = _RIGHT_RE.search(body)

    if bonus == 0.0 and bonus_m:
        bonus = _to_float(bonus_m.group(1))
    if cash == 0.0 and cash_m:
        cash = _to_float(cash_m.group(1))
    if right == 0.0 and right_m:
        right = _to_float(right_m.group(1))

    cash_is_per_share = False
    if bonus == 0.0 and cash == 0.0 and right == 0.0:
        bonus, cash, right, cash_is_per_share = _extract_amounts_from_text(f"{headline} {body}")
    elif cash == 0.0 and _PER_SHARE_RE.search(combined):
        _, cash_ps, _, is_ps = _extract_amounts_from_text(combined)
        if is_ps:
            cash = cash_ps
            cash_is_per_share = True

    is_dividend_text = _is_explicit_zero_dividend_disclosure(combined, bonus_m, cash_m)
    return bonus, cash, right, cash_is_per_share, is_dividend_text


def _enrich_timing_and_ltp(
    item: dict[str, Any], ltp_map: dict[str, float] | None = None
) -> dict[str, Any]:
    """Compute last_trading_day from book_close_date and attach LTP if available."""
    bc = item.get("book_close_date")
    item["last_trading_day"] = calculate_last_trading_day(bc) if bc else None
    if isinstance(ltp_map, dict):
        sym = str(item.get("symbol") or "").upper()
        ltp_val = ltp_map.get(sym)
        if ltp_val and ltp_val > 0:
            item["ltp"] = round(float(ltp_val), 2)
    item.setdefault("ltp", None)
    item.setdefault("cash_is_per_share", False)
    item.setdefault("announcement_time", None)
    return item


def parse_disclosure_item(
    item: dict[str, Any],
    company_map: dict[str, str],
    ltp_map: dict[str, float] | None = None,
) -> dict[str, Any] | None:
    """Parse one item from NEPSE /api/nots/news/companies/disclosure into a dividend/right record."""
    headline = str(item.get("newsHeadline") or "").strip()
    body = _strip_html(item.get("newsBody"))
    combined = f"{headline}\n{body}"
    lower_combined = combined.lower()

    if not any(
        kw in lower_combined
        for kw in ("dividend", "bonus", "cash", "right", "book close", "agm", "per equity share", "per share")
    ):
        return None

    sec = item.get("security") or {}
    symbol = str(sec.get("symbol") or "").strip().upper()
    if not symbol:
        match = _SYMBOL_IN_HEADLINE_RE.search(headline)
        if match:
            symbol = match.group(1).upper()
    if not symbol or not _ALPHA_SYMBOL_RE.match(symbol):
        return None

    bc_m = _BOOK_CLOSE_RE.search(body)
    fy = _extract_fy(headline, body)

    bonus, cash, right, cash_is_per_share, is_dividend_text = _extract_notice_rates(
        headline, body
    )
    if bonus == 0.0 and cash == 0.0 and right == 0.0 and not is_dividend_text:
        return None

    ann_date, ann_time = _split_datetime(item.get("addedDate"))
    book_close_date = parse_and_validate_book_close(
        bc_m.group(1) if bc_m else None, ann_date
    )

    is_agm = "agm" in lower_combined or "annual general meeting" in lower_combined
    status = "agm_notice" if is_agm else "proposed"
    status_label = "AGM Notice" if is_agm else "Proposed"

    record = {
        "symbol": symbol,
        "company_name": sec.get("securityName") or company_map.get(symbol) or symbol,
        "fiscal_year": fy,
        "bonus_percent": bonus,
        "cash_percent": cash,
        "cash_is_per_share": cash_is_per_share,
        "right_percent": right,
        "book_close_date": book_close_date,
        "last_trading_day": None,
        "announcement_date": ann_date,
        "announcement_time": ann_time,
        "ltp": None,
        "status": status,
        "status_label": status_label,
        "source_kind": "disclosure",
        "headline": headline,
        "is_live": False,
    }
    return _enrich_timing_and_ltp(record, ltp_map)


def parse_dividend_notice(
    symbol: str,
    company_name: str,
    notice: dict[str, Any],
    ltp_map: dict[str, float] | None = None,
) -> dict[str, Any] | None:
    """Parse one item from NEPSE /api/nots/application/dividend/{security_id}."""
    cn = notice.get("companyNews") or {}
    dn = cn.get("dividendsNotice") or {}
    if not dn:
        return None

    headline = str(cn.get("newsHeadline") or "").strip()
    body = _strip_html(cn.get("newsBody"))
    bonus = _to_float(dn.get("bonusShare"))
    cash = _to_float(dn.get("cashDividend"))
    right = _to_float(dn.get("rightShare"))
    bonus, cash, right, cash_is_per_share, is_dividend_text = _extract_notice_rates(
        headline, body, bonus, cash, right
    )
    if bonus == 0.0 and cash == 0.0 and right == 0.0:
        if _NON_DECLARATION_DIVIDEND_RE.search(f"{headline}\n{body}"):
            return None
        has_explicit_zero_dn = dn.get("bonusShare") is not None or dn.get("cashDividend") is not None
        if not (has_explicit_zero_dn or is_dividend_text):
            return None

    fy_obj = dn.get("financialYear") or {}
    fy = _normalize_fy(fy_obj.get("fyNameNepali") or fy_obj.get("fyName")) or _extract_fy(headline, body)
    ann_date, ann_time = _split_datetime(cn.get("addedDate"))

    bc = cn.get("bookCloseNotice") or {}
    agm = cn.get("agmNotice") or {}
    bc_raw = bc.get("rightBookCloseDate") or bc.get("bookCloseDate") or agm.get("bookCloseDate")
    book_close = parse_and_validate_book_close(bc_raw, ann_date)

    record = {
        "symbol": symbol.upper(),
        "company_name": company_name or symbol.upper(),
        "fiscal_year": fy,
        "bonus_percent": bonus,
        "cash_percent": cash,
        "cash_is_per_share": cash_is_per_share,
        "right_percent": right,
        "book_close_date": book_close,
        "last_trading_day": None,
        "announcement_date": ann_date,
        "announcement_time": ann_time,
        "ltp": None,
        "status": "proposed",
        "status_label": "Proposed",
        "source_kind": "dividend",
        "headline": headline,
        "is_live": False,
    }
    return _enrich_timing_and_ltp(record, ltp_map)


def parse_agm_notice(
    symbol: str,
    company_name: str,
    notice: dict[str, Any],
    ltp_map: dict[str, float] | None = None,
) -> dict[str, Any] | None:
    """Parse one item from NEPSE /api/nots/application/agm/{security_id}."""
    cn = notice.get("companyNews") or {}
    agm = cn.get("agmNotice") or {}
    if not agm:
        return None

    headline = str(cn.get("newsHeadline") or "").strip()
    body = _strip_html(cn.get("newsBody"))
    bonus = _to_float(agm.get("bonusShare"))
    cash = _to_float(agm.get("cashDividend"))
    right = _to_float(agm.get("rightShare"))
    bonus, cash, right, cash_is_per_share, is_dividend_text = _extract_notice_rates(
        headline, body, bonus, cash, right
    )
    if bonus == 0.0 and cash == 0.0 and right == 0.0 and not is_dividend_text:
        return None

    ann_date, ann_time = _split_datetime(cn.get("addedDate"))
    book_close = parse_and_validate_book_close(agm.get("bookCloseDate"), ann_date)
    fy = _extract_fy(headline, body)

    record = {
        "symbol": symbol.upper(),
        "company_name": company_name or symbol.upper(),
        "fiscal_year": fy,
        "bonus_percent": bonus,
        "cash_percent": cash,
        "cash_is_per_share": cash_is_per_share,
        "right_percent": right,
        "book_close_date": book_close,
        "last_trading_day": None,
        "announcement_date": ann_date,
        "announcement_time": ann_time,
        "ltp": None,
        "status": "agm_notice",
        "status_label": "AGM Notice",
        "source_kind": "agm",
        "headline": headline,
        "is_live": False,
    }
    return _enrich_timing_and_ltp(record, ltp_map)


def parse_company_news_item(
    symbol: str,
    company_name: str,
    news_entry: dict[str, Any],
    ltp_map: dict[str, float] | None = None,
) -> dict[str, Any] | None:
    """Parse book-close or right/dividend notices from /api/nots/application/company-news/{id}."""
    cn = news_entry.get("companyNews") or {}
    if not cn:
        return None

    headline = str(cn.get("newsHeadline") or "").strip()
    body = _strip_html(cn.get("newsBody"))
    bc = cn.get("bookCloseNotice") or {}
    agm = cn.get("agmNotice") or {}

    if (
        not bc
        and not agm
        and not _BC_OR_AGM_HEADLINE_RE.search(headline)
        and not _is_explicit_zero_dividend_disclosure(
            f"{headline}\n{body}", _BONUS_RE.search(body), _CASH_RE.search(body)
        )
    ):
        return None

    ann_date, ann_time = _split_datetime(cn.get("addedDate"))
    bc_raw = _extract_bc_raw_from_news(cn)
    book_close = parse_and_validate_book_close(bc_raw, ann_date)

    bonus = _to_float(bc.get("bonusShare") or agm.get("bonusShare"))
    cash = _to_float(bc.get("cashDividend") or agm.get("cashDividend"))
    right = _to_float(bc.get("rightShare") or agm.get("rightShare"))
    bonus, cash, right, cash_is_per_share, is_dividend_text = _extract_notice_rates(
        headline, body, bonus, cash, right
    )
    if bonus == 0.0 and cash == 0.0 and right == 0.0 and not is_dividend_text:
        return None

    fy = _extract_fy(headline, body)
    is_agm = bool(agm) or "agm" in headline.lower()

    record = {
        "symbol": symbol.upper(),
        "company_name": company_name or symbol.upper(),
        "fiscal_year": fy,
        "bonus_percent": bonus,
        "cash_percent": cash,
        "cash_is_per_share": cash_is_per_share,
        "right_percent": right,
        "book_close_date": book_close,
        "last_trading_day": None,
        "announcement_date": ann_date,
        "announcement_time": ann_time,
        "ltp": None,
        "status": "agm_notice" if is_agm else "proposed",
        "status_label": "AGM Notice" if is_agm else "Proposed",
        "source_kind": "company_news",
        "headline": headline,
        "is_live": False,
    }
    return _enrich_timing_and_ltp(record, ltp_map)


def parse_corporate_action(
    symbol: str,
    company_name: str,
    action: dict[str, Any],
    ltp_map: dict[str, float] | None = None,
) -> dict[str, Any] | None:
    """Parse one item from NEPSE /api/nots/security/corporate-actions/{security_id}."""
    bonus = _to_float(action.get("bonusPercentage"))
    cash = _to_float(action.get("cashDividend"))
    right = _to_float(action.get("rightPercentage"))
    if bonus == 0.0 and cash == 0.0 and right == 0.0:
        return None

    active_status = str(action.get("activeStatus") or "").upper()
    is_approved = "APPROVED" in active_status
    ann_date, ann_time = _split_datetime(action.get("submittedDate"))

    record = {
        "symbol": symbol.upper(),
        "company_name": company_name or symbol.upper(),
        "fiscal_year": _normalize_fy(action.get("fiscalYear")),
        "bonus_percent": bonus,
        "cash_percent": cash,
        "cash_is_per_share": False,
        "right_percent": right,
        "book_close_date": None,
        "last_trading_day": None,
        "announcement_date": ann_date,
        "announcement_time": ann_time,
        "ltp": None,
        "status": "approved" if is_approved else "proposed",
        "status_label": "Approved" if is_approved else "Proposed",
        "source_kind": "corporate_action",
        "headline": None,
        "is_live": False,
    }
    return _enrich_timing_and_ltp(record, ltp_map)


def _record_key(item: dict[str, Any]) -> str:
    """Build a stable deduplication key per symbol and fiscal year (or announcement)."""
    symbol = str(item.get("symbol") or "").upper()
    fy = item.get("fiscal_year")
    if fy:
        return f"{symbol}:{fy}"
    ann = item.get("announcement_date") or ""
    return (
        f"{symbol}:{ann}:{item.get('bonus_percent', 0)}:"
        f"{item.get('cash_percent', 0)}:{item.get('right_percent', 0)}"
    )


def _pct_tuple(item: dict[str, Any]) -> tuple[float, float, float]:
    """Return canonical (bonus, cash, right) percentages for matching."""
    return (
        _to_float(item.get("bonus_percent")),
        _to_float(item.get("cash_percent")),
        _to_float(item.get("right_percent")),
    )


def _dates_within_cycle(
    date_a: str | None, date_b: str | None, max_days: int = 120
) -> bool:
    """Return True if dates belong to one announcement cycle or either date is absent."""
    if not date_a or not date_b:
        return True
    try:
        return abs((date.fromisoformat(date_a) - date.fromisoformat(date_b)).days) <= max_days
    except ValueError:
        return True


def _find_matching_key(
    merged: dict[str, dict[str, Any]], item: dict[str, Any]
) -> str:
    """Match by (symbol, fiscal_year), or attach fy-less book-close/right notice to matching pcts."""
    exact = _record_key(item)
    if exact in merged:
        # Keep separate if one is a pure right issue and the other is pure dividend in same FY
        prev = merged[exact]
        prev_is_right_only = (
            _to_float(prev.get("right_percent")) > 0
            and _to_float(prev.get("bonus_percent")) == 0
            and _to_float(prev.get("cash_percent")) == 0
        )
        new_is_right_only = (
            _to_float(item.get("right_percent")) > 0
            and _to_float(item.get("bonus_percent")) == 0
            and _to_float(item.get("cash_percent")) == 0
        )
        if prev_is_right_only != new_is_right_only:
            if new_is_right_only:
                return f"{exact}:right"

            # Keep the dividend at the canonical key when it arrives after a
            # right-only record for the same fiscal year.
            merged[f"{exact}:right"] = merged.pop(exact)
            return exact
        return exact

    symbol = str(item.get("symbol") or "").upper()
    fy = item.get("fiscal_year")
    pcts = _pct_tuple(item)
    item_date = item.get("announcement_date")

    if not fy:
        for k, existing in merged.items():
            if existing.get("symbol") != symbol:
                continue
            if _pct_tuple(existing) == pcts and _dates_within_cycle(
                existing.get("announcement_date"), item_date
            ):
                return k
    else:
        for k, existing in list(merged.items()):
            if existing.get("symbol") != symbol or existing.get("fiscal_year"):
                continue
            if _pct_tuple(existing) == pcts and _dates_within_cycle(
                existing.get("announcement_date"), item_date
            ):
                merged[exact] = merged.pop(k)
                merged[exact]["fiscal_year"] = fy
                return exact

    return exact


_STATUS_RANK = {"proposed": 1, "agm_notice": 2, "approved": 3}


def _merge_one(
    merged: dict[str, dict[str, Any]],
    raw: dict[str, Any],
    *,
    mark_live: bool,
    ltp_map: dict[str, float] | None = None,
) -> None:
    """Insert or enrich a single normalized dividend record inside merged map."""
    item = dict(raw)
    if mark_live:
        item["is_live"] = True
    key = _find_matching_key(merged, item)
    prev = merged.get(key)
    if not prev:
        merged[key] = _enrich_timing_and_ltp(item, ltp_map)
    else:
        combined = dict(prev)
        if item.get("company_name") and item["company_name"] != item["symbol"]:
            combined["company_name"] = item["company_name"]

        for pct_field in ("bonus_percent", "cash_percent", "right_percent"):
            new_val = _to_float(item.get(pct_field))
            old_val = _to_float(prev.get(pct_field))
            if new_val > 0 and (old_val == 0 or item.get("source_kind") != "corporate_action"):
                combined[pct_field] = new_val

        if item.get("cash_is_per_share"):
            combined["cash_is_per_share"] = True

        if item.get("book_close_date"):
            # Only attach book close if valid relative to combined announcement date
            valid_bc = parse_and_validate_book_close(
                item["book_close_date"], combined.get("announcement_date")
            )
            if valid_bc:
                combined["book_close_date"] = valid_bc

        if item.get("announcement_date"):
            prev_dt = (prev.get("announcement_date") or "", prev.get("announcement_time") or "")
            new_dt = (item.get("announcement_date") or "", item.get("announcement_time") or "")
            if not prev.get("announcement_date") or new_dt > prev_dt:
                combined["announcement_date"] = item["announcement_date"]
                combined["announcement_time"] = item.get("announcement_time")

        if item.get("ltp") and float(item["ltp"]) > 0:
            combined["ltp"] = item["ltp"]

        if item.get("face_value") and _to_float(item.get("face_value")) > 0:
            combined["face_value"] = round(float(item["face_value"]), 2)

        if item.get("headline") and not combined.get("headline"):
            combined["headline"] = item["headline"]

        prev_rank = _STATUS_RANK.get(prev.get("status", "proposed"), 1)
        new_rank = _STATUS_RANK.get(item.get("status", "proposed"), 1)
        if new_rank >= prev_rank:
            combined["status"] = item.get("status", "proposed")
            combined["status_label"] = item.get("status_label", "Proposed")

        if mark_live:
            combined["is_live"] = True
        merged[key] = _enrich_timing_and_ltp(combined, ltp_map)

    right_key = f"{key}:right"
    if (
        not key.endswith(":right")
        and right_key in merged
        and _to_float(merged[key].get("right_percent")) > 0
    ):
        extra_right = merged.pop(right_key)
        if extra_right.get("book_close_date") and not merged[key].get("book_close_date"):
            valid_bc = parse_and_validate_book_close(
                extra_right["book_close_date"], merged[key].get("announcement_date")
            )
            if valid_bc:
                merged[key]["book_close_date"] = valid_bc
                _enrich_timing_and_ltp(merged[key], ltp_map)
        if _STATUS_RANK.get(extra_right.get("status", "proposed"), 1) > _STATUS_RANK.get(
            merged[key].get("status", "proposed"), 1
        ):
            merged[key]["status"] = extra_right["status"]
            merged[key]["status_label"] = extra_right.get("status_label", "Proposed")


def merge_announcements(
    existing: list[dict[str, Any]],
    incoming: list[dict[str, Any]],
    *,
    mark_live: bool = False,
    ltp_map: dict[str, float] | None = None,
    max_items: int = MAX_STORED_ITEMS,
) -> list[dict[str, Any]]:
    """Merge dividend announcements without duplicates and sort newest first."""
    merged: dict[str, dict[str, Any]] = {}

    for raw_existing in existing:
        copy = dict(raw_existing)
        copy["is_live"] = False
        _merge_one(merged, copy, mark_live=False, ltp_map=ltp_map)

    for raw in incoming:
        _merge_one(merged, raw, mark_live=mark_live, ltp_map=ltp_map)

    sorted_items = sorted(
        merged.values(),
        key=lambda x: (
            x.get("announcement_date") or "",
            x.get("announcement_time") or "",
            x.get("book_close_date") or "",
            x.get("fiscal_year") or "",
            x.get("symbol") or "",
        ),
        reverse=True,
    )
    return sorted_items[:max_items]


class DatabaseUnavailableError(RuntimeError):
    """Raised when the required Neon database is missing or unavailable."""


class DividendStore:
    """Persist and load announcements in Neon with optional Upstash Redis snapshot cache."""

    def __init__(
        self,
        cache_ttl_seconds: int = 60,
        redis_cache: UpstashSnapshotCache | None = None,
    ) -> None:
        self.cache_ttl_seconds = cache_ttl_seconds
        self.redis_cache = redis_cache or UpstashSnapshotCache()
        self._memory_snapshot: dict[str, Any] | None = None
        self._memory_expires_at: float = 0.0

    def invalidate_memory_cache(self) -> None:
        self._memory_snapshot = None
        self._memory_expires_at = 0.0

    @staticmethod
    def _canonical_snapshot(payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "last_updated": payload.get("last_updated"),
            "batch_cursor": int(payload.get("batch_cursor", 0)),
            "total_companies": int(payload.get("total_companies", 0)),
            "source": "neon",
            "items": payload.get("items", []),
        }

    async def load(
        self,
        *,
        bypass_cache: bool = False,
        use_memory_cache: bool = True,
    ) -> dict[str, Any]:
        """Load saved announcements from Redis cache (when configured) or Neon."""
        if not database_configured():
            raise DatabaseUnavailableError("DATABASE_URL is required for dividend storage.")

        use_redis = self.redis_cache.is_configured()
        now = time.monotonic()
        if (
            not bypass_cache
            and use_memory_cache
            and not use_redis
            and self._memory_snapshot is not None
            and now < self._memory_expires_at
        ):
            return self._memory_snapshot

        if not bypass_cache and use_redis:
            cached = await self.redis_cache.get_snapshot()
            if cached is not None:
                return cached

        try:
            data = await asyncio.to_thread(load_dividend_snapshot)
        except Exception as exc:
            logger.exception("Failed to load dividend data from Neon")
            raise DatabaseUnavailableError("Could not read dividend data from Neon.") from exc

        if data is None:
            data = {
                "last_updated": None,
                "batch_cursor": 0,
                "total_companies": 0,
                "source": "neon",
                "items": [],
            }
        else:
            data["source"] = "neon"

        if use_memory_cache:
            self._memory_snapshot = data
            self._memory_expires_at = now + self.cache_ttl_seconds
        if use_redis:
            await self.redis_cache.set_snapshot(self._canonical_snapshot(data))
        return data

    def _build_storage_payload(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        clean_items = [
            {k: v for k, v in item.items() if k != "is_live"}
            for item in snapshot.get("items", [])
        ]
        return {
            "last_updated": snapshot.get("last_updated") or utc_now_iso(),
            "batch_cursor": int(snapshot.get("batch_cursor", 0)),
            "total_companies": int(snapshot.get("total_companies", 0)),
            "items": clean_items,
            "company_profiles": snapshot.get("company_profiles", []),
        }

    async def save(
        self, snapshot: dict[str, Any], *, update_cursor: bool = True
    ) -> dict[str, Any]:
        """Persist an updated snapshot to Neon and refresh Upstash Redis."""
        if not database_configured():
            raise DatabaseUnavailableError("DATABASE_URL is required for dividend storage.")

        payload = self._build_storage_payload(snapshot)
        try:
            saved = await asyncio.to_thread(
                save_dividend_snapshot, payload, update_cursor=update_cursor
            )
        except Exception as exc:
            logger.exception("Failed to save dividend data to Neon")
            raise DatabaseUnavailableError("Could not save dividend data to Neon.") from exc

        payload.update(
            {
                "last_updated": saved["last_updated"],
                "batch_cursor": saved["batch_cursor"],
                "total_companies": saved["total_companies"],
                "company_profiles_saved": saved.get("company_profiles_saved", 0),
                "source": "neon",
            }
        )
        # Invalidate memory cache and update Redis so every reader immediately sees new rows.
        self.invalidate_memory_cache()
        if self.redis_cache.is_configured():
            await self.redis_cache.set_snapshot(self._canonical_snapshot(payload))
        return payload


class NepseDividendFetcher:
    """Fetches NEPSE disclosures, LTPs, and per-company dividend/AGM/news/corporate actions."""

    def _init_session_metadata(
        self,
    ) -> tuple[
        dict[str, str], dict[str, str], dict[str, int], list[str], dict[str, float], int
    ]:
        nepse = Nepse()
        headers = nepse._get_auth_headers()
        stock_payload_id = nepse._get_stock_payload_id()
        comp_list = nepse.get_company_list()
        sec_list = nepse.get_security_list()

        ltp_map: dict[str, float] = {}
        try:
            for item in nepse.get_today_price() or []:
                sym = str(item.get("symbol") or "").strip().upper()
                if sym:
                    price = (
                        item.get("lastUpdatedPrice")
                        or item.get("closePrice")
                        or item.get("previousDayClosePrice")
                        or 0
                    )
                    if price:
                        ltp_map[sym] = float(price)
        except Exception:
            pass

        company_map = {
            str(c["symbol"]).upper(): str(c.get("companyName") or c["symbol"])
            for c in comp_list
            if c.get("symbol")
        }
        sec_id_map = {
            str(s["symbol"]).upper(): int(s["id"])
            for s in sec_list
            if s.get("symbol") and s.get("id") is not None
        }
        # Alpha-only equity tickers (exclude debentures/bonds with digits)
        active_eq = sorted(
            {
                str(c["symbol"]).upper()
                for c in comp_list
                if c.get("instrumentType") == "Equity"
                and c.get("status") == "A"
                and _ALPHA_SYMBOL_RE.match(str(c["symbol"]).strip())
            }
            & {
                str(s["symbol"]).upper()
                for s in sec_list
                if s.get("activeStatus") == "A"
            }
        )
        return headers, company_map, sec_id_map, active_eq, ltp_map, stock_payload_id

    async def _get_json(self, session: aiohttp.ClientSession, url: str) -> Any:
        for attempt in range(3):
            try:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=12)) as resp:
                    if resp.status == 200:
                        return await resp.json()
                    if resp.status in (429, 502, 503, 504) and attempt < 2:
                        await asyncio.sleep(0.4 * (attempt + 1))
                        continue
                    return []
            except Exception:
                if attempt == 2:
                    raise
                await asyncio.sleep(0.4 * (attempt + 1))
        return []

    async def _post_json(
        self, session: aiohttp.ClientSession, url: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """POST to a NEPSE JSON endpoint, retrying transient server responses."""
        for attempt in range(3):
            try:
                async with session.post(
                    url,
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=12),
                ) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        return data if isinstance(data, dict) else {}
                    if resp.status in (429, 502, 503, 504) and attempt < 2:
                        await asyncio.sleep(0.4 * (attempt + 1))
                        continue
                    return {}
            except Exception:
                if attempt == 2:
                    raise
                await asyncio.sleep(0.4 * (attempt + 1))
        return {}

    async def _fetch_company_profile(
        self,
        session: aiohttp.ClientSession,
        symbol: str,
        security_id: int,
        payload_id: int,
        company_name: str,
    ) -> dict[str, Any] | None:
        """Build a company profile using NEPSE security.faceValue first, then capital/shares."""
        details = await self._post_json(
            session,
            f"{Nepse.BASE_URL}/api/nots/security/{security_id}",
            {"id": payload_id},
        )
        if not details:
            return None
        security = details.get("security")
        if not isinstance(security, dict):
            security = {}
        company = security.get("companyId")
        if not isinstance(company, dict):
            company = {}

        listed_shares = _positive_decimal(details.get("stockListedShares"))
        paid_up_capital = _positive_decimal(details.get("paidUpCapital"))
        face_value = resolve_face_value(
            security.get("faceValue"),
            paid_up_capital=paid_up_capital,
            listed_shares=listed_shares,
        )
        nepse_company_id = company.get("id")
        isin = str(security.get("isin") or "").strip() or None
        listing_date = str(security.get("listingDate") or "").strip() or None

        if (
            face_value is None
            and listed_shares is None
            and paid_up_capital is None
            and nepse_company_id is None
            and isin is None
            and listing_date is None
        ):
            return None

        return {
            "symbol": symbol.strip().upper(),
            "name": str(company.get("companyName") or company_name or symbol).strip(),
            "nepse_security_id": security_id,
            "nepse_company_id": nepse_company_id,
            "face_value": str(face_value) if face_value is not None else None,
            "listed_shares": str(listed_shares) if listed_shares is not None else None,
            "paid_up_capital": str(paid_up_capital) if paid_up_capital is not None else None,
            "isin": isin,
            "listing_date": listing_date,
        }

    async def _fetch_company_records(
        self,
        session: aiohttp.ClientSession,
        symbol: str,
        sec_id: int,
        company_name: str,
        ltp_map: dict[str, float] | None = None,
    ) -> list[dict[str, Any]]:
        base = Nepse.BASE_URL
        divs_raw, agms_raw, news_raw, cas_raw = await asyncio.gather(
            self._get_json(session, f"{base}/api/nots/application/dividend/{sec_id}"),
            self._get_json(session, f"{base}/api/nots/application/agm/{sec_id}"),
            self._get_json(session, f"{base}/api/nots/application/company-news/{sec_id}"),
            self._get_json(session, f"{base}/api/nots/security/corporate-actions/{sec_id}"),
        )

        items: list[dict[str, Any]] = []
        if isinstance(divs_raw, list):
            for entry in divs_raw[:3]:
                parsed = parse_dividend_notice(symbol, company_name, entry, ltp_map)
                if parsed:
                    items.append(parsed)
        if isinstance(agms_raw, list):
            for entry in agms_raw[:3]:
                parsed = parse_agm_notice(symbol, company_name, entry, ltp_map)
                if parsed:
                    items.append(parsed)
        if isinstance(news_raw, list):
            for entry in news_raw[:10]:
                parsed = parse_company_news_item(symbol, company_name, entry, ltp_map)
                if parsed:
                    items.append(parsed)
        if isinstance(cas_raw, list):
            for entry in cas_raw[:3]:
                parsed = parse_corporate_action(symbol, company_name, entry, ltp_map)
                if parsed:
                    items.append(parsed)
        if isinstance(news_raw, list) and items:
            resolve_book_close_from_news(items, news_raw)
        return items

    async def fetch_disclosures(
        self,
    ) -> tuple[
        list[dict[str, Any]],
        dict[str, str],
        dict[str, int],
        list[str],
        dict[str, str],
        dict[str, float],
        list[dict[str, Any]],
        int,
    ]:
        """Fetch the 1-call NEPSE company disclosure feed plus today's LTPs (~0.5s)."""
        (
            headers,
            company_map,
            sec_id_map,
            active_eq,
            ltp_map,
            stock_payload_id,
        ) = await asyncio.to_thread(self._init_session_metadata)
        connector = aiohttp.TCPConnector(ssl=False, limit=8)
        async with aiohttp.ClientSession(connector=connector, headers=headers) as session:
            disc = await self._get_json(
                session, f"{Nepse.BASE_URL}/api/nots/news/companies/disclosure"
            )

        items: list[dict[str, Any]] = []
        raw_disclosures: list[dict[str, Any]] = []
        if isinstance(disc, dict):
            raw_disclosures = list(disc.get("companyNews") or [])
            for entry in raw_disclosures:
                parsed = parse_disclosure_item(entry, company_map, ltp_map)
                if parsed:
                    items.append(parsed)
            if items and raw_disclosures:
                resolve_book_close_from_news(items, raw_disclosures)

        return (
            items,
            company_map,
            sec_id_map,
            active_eq,
            headers,
            ltp_map,
            raw_disclosures,
            stock_payload_id,
        )

    async def _fetch_records_and_profile(
        self,
        session: aiohttp.ClientSession,
        symbol: str,
        sec_id: int,
        payload_id: int,
        company_name: str,
        ltp_map: dict[str, float] | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any] | None, int]:
        """Fetch announcements and security profile concurrently while isolating per-call failures."""
        records_res, profile_res = await asyncio.gather(
            self._fetch_company_records(session, symbol, sec_id, company_name, ltp_map),
            self._fetch_company_profile(session, symbol, sec_id, payload_id, company_name),
            return_exceptions=True,
        )
        err_count = 0
        if isinstance(records_res, Exception):
            err_count += 1
            items: list[dict[str, Any]] = []
        else:
            items = records_res
        if isinstance(profile_res, Exception):
            err_count += 1
            profile: dict[str, Any] | None = None
        else:
            profile = profile_res
        return items, profile, err_count

    async def fetch_symbol(self, symbol: str) -> tuple[list[dict[str, Any]], dict[str, float]]:
        """Fetch live dividend, AGM, company_news, and corporate action records for one company."""
        items, ltp_map, _ = await self.fetch_symbol_with_profile(symbol)
        return items, ltp_map

    async def fetch_symbol_with_profile(
        self, symbol: str
    ) -> tuple[list[dict[str, Any]], dict[str, float], dict[str, Any] | None]:
        """Fetch live records and security profile for one company in a single NEPSE session."""
        sym = symbol.strip().upper()
        headers, company_map, sec_id_map, _, ltp_map, stock_payload_id = await asyncio.to_thread(
            self._init_session_metadata
        )
        sec_id = sec_id_map.get(sym)
        if not sec_id:
            raise ValueError(f"Symbol '{sym}' was not found in NEPSE security list.")

        connector = aiohttp.TCPConnector(ssl=False, limit=5)
        async with aiohttp.ClientSession(connector=connector, headers=headers) as session:
            items, profile, err_count = await self._fetch_records_and_profile(
                session,
                sym,
                sec_id,
                stock_payload_id,
                company_map.get(sym, sym),
                ltp_map,
            )
            if err_count and not items and profile is None:
                raise RuntimeError(f"Failed to fetch NEPSE records for {sym}.")
        return items, ltp_map, profile

    async def fetch_batch(
        self, cursor: int = 0, batch_size: int = DEFAULT_BATCH_SIZE
    ) -> dict[str, Any]:
        """Fetch latest disclosures plus a rotating batch of active alpha-only Equity companies."""
        (
            disc_items,
            company_map,
            sec_id_map,
            active_eq,
            headers,
            ltp_map,
            raw_disclosures,
            stock_payload_id,
        ) = await self.fetch_disclosures()
        total = len(active_eq)
        if total == 0:
            return {
                "items": disc_items,
                "company_profiles": [],
                "ltp_map": ltp_map,
                "next_cursor": 0,
                "total_companies": 0,
                "errors": 0,
            }

        start = cursor % total
        end = start + batch_size
        if end <= total:
            batch_syms = active_eq[start:end]
        else:
            batch_syms = active_eq[start:] + active_eq[: end - total]
        next_cursor = end % total

        connector = aiohttp.TCPConnector(ssl=False, limit=8)
        sem = asyncio.Semaphore(5)
        batch_items: list[dict[str, Any]] = list(disc_items)
        company_profiles: list[dict[str, Any]] = []
        errors = 0

        async with aiohttp.ClientSession(connector=connector, headers=headers) as session:
            async def run_one(
                sym: str,
            ) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
                nonlocal errors
                sec_id = sec_id_map.get(sym)
                if not sec_id:
                    return [], None
                async with sem:
                    items, profile, err_count = await self._fetch_records_and_profile(
                        session,
                        sym,
                        sec_id,
                        stock_payload_id,
                        company_map.get(sym, sym),
                        ltp_map,
                    )
                    errors += err_count
                    return items, profile

            results = await asyncio.gather(*(run_one(s) for s in batch_syms))
            for items, profile in results:
                batch_items.extend(items)
                if profile:
                    company_profiles.append(profile)

        return {
            "items": batch_items,
            "company_profiles": company_profiles,
            "raw_disclosures": raw_disclosures,
            "ltp_map": ltp_map,
            "next_cursor": next_cursor,
            "total_companies": total,
            "errors": errors,
        }


def _attach_profile_face_values(
    items: list[dict[str, Any]], company_profiles: list[dict[str, Any]]
) -> None:
    """Attach freshly fetched face_value onto matching announcement rows in memory."""
    face_value_by_symbol: dict[str, float] = {}
    for profile in company_profiles:
        sym = str(profile.get("symbol") or "").strip().upper()
        fv = _positive_decimal(profile.get("face_value"))
        if sym and fv is not None:
            face_value_by_symbol[sym] = round(float(fv), 2)
    if not face_value_by_symbol:
        return
    for item in items:
        fv = face_value_by_symbol.get(str(item.get("symbol") or "").strip().upper())
        if fv and fv > 0:
            item["face_value"] = fv


def _ltp_by_symbol(items: list[dict[str, Any]]) -> dict[str, float]:
    """Extract normalized symbol -> LTP map from announcement items."""
    prices: dict[str, float] = {}
    for item in items:
        sym = str(item.get("symbol") or "").strip().upper()
        ltp = item.get("ltp")
        if sym and ltp is not None:
            try:
                val = round(float(ltp), 2)
            except (TypeError, ValueError):
                continue
            if val > 0:
                prices[sym] = val
    return prices


class ReloadCooldownError(Exception):
    """Raised when live NEPSE reload is requested before cooldown expires."""

    def __init__(self, remaining_seconds: int) -> None:
        self.remaining_seconds = remaining_seconds
        super().__init__(
            f"Please wait {remaining_seconds} seconds before checking live NEPSE updates."
        )


class DividendService:
    """Coordinates saved reads, scheduled updates, and cooldown-protected live reloads."""

    def __init__(
        self,
        store: DividendStore | None = None,
        fetcher: NepseDividendFetcher | None = None,
        cooldown_seconds: int = RELOAD_COOLDOWN_SECONDS,
    ) -> None:
        self.store = store or DividendStore()
        self.fetcher = fetcher or NepseDividendFetcher()
        self.cooldown_seconds = cooldown_seconds

    async def _get_cooldown_remaining(self) -> int:
        if not database_configured():
            raise DatabaseUnavailableError("DATABASE_URL is required for dividend storage.")
        try:
            return await asyncio.to_thread(
                get_reload_cooldown_remaining, self.cooldown_seconds
            )
        except Exception as exc:
            logger.exception("Failed to read the reload cooldown from Neon")
            raise DatabaseUnavailableError("Could not read the reload cooldown from Neon.") from exc

    def _cooldown_from_until(self, cooldown_until_raw: str | None) -> tuple[int, str | None]:
        if not cooldown_until_raw:
            return 0, None
        try:
            target = datetime.fromisoformat(cooldown_until_raw.replace("Z", "+00:00"))
        except ValueError:
            return 0, None
        if target.tzinfo is None:
            target = target.replace(tzinfo=timezone.utc)
        remaining = math.ceil((target - datetime.now(timezone.utc)).total_seconds())
        remaining = min(self.cooldown_seconds, max(0, int(remaining)))
        if remaining <= 0:
            return 0, None
        return remaining, target.astimezone(timezone.utc).replace(microsecond=0).isoformat()

    async def get_saved_dividends(self) -> dict[str, Any]:
        """Return saved dividend data without touching NEPSE (or Neon when Redis is warm)."""
        if not database_configured():
            raise DatabaseUnavailableError("DATABASE_URL is required for dividend storage.")

        data: dict[str, Any] | None = None
        cooldown_remaining = 0
        cooldown_until: str | None = None

        if self.store.redis_cache.is_configured():
            cached, cooldown_raw = await self.store.redis_cache.get_snapshot_and_cooldown()
            if cached is not None:
                data = cached
                cooldown_remaining, cooldown_until = self._cooldown_from_until(cooldown_raw)

        if data is None:
            data = await self.store.load(
                bypass_cache=self.store.redis_cache.is_configured(),
                use_memory_cache=False,
            )
            cooldown_remaining = await self._get_cooldown_remaining()
            if cooldown_remaining > 0:
                cooldown_until = _utc_future_iso(cooldown_remaining)
                if self.store.redis_cache.is_configured():
                    await self.store.redis_cache.set_cooldown(
                        cooldown_until, cooldown_remaining
                    )

        return {
            "last_updated": data.get("last_updated"),
            "reloaded_at": None,
            "source": data.get("source", "neon"),
            "cooldown_seconds": self.cooldown_seconds,
            "cooldown_remaining_seconds": cooldown_remaining,
            "cooldown_until": cooldown_until,
            "total_companies": data.get("total_companies", 0),
            "items": data.get("items", []),
        }

    async def reload_live(self, symbol: str | None = None) -> dict[str, Any]:
        """Fetch live NEPSE data with cooldown, merge into existing records, and save."""
        clean_symbol = symbol.strip().upper() if symbol and symbol.strip() else None
        if clean_symbol and not _ALPHA_SYMBOL_RE.match(clean_symbol):
            raise ValueError("Stock symbol must contain letters only (e.g. NABIL, UNL, NICA).")

        remaining = await self._get_cooldown_remaining()
        if remaining > 0:
            raise ReloadCooldownError(remaining)

        if not database_configured():
            raise DatabaseUnavailableError("DATABASE_URL is required for dividend storage.")
        try:
            remaining = await asyncio.to_thread(
                reserve_reload_slot, self.cooldown_seconds
            )
        except Exception as exc:
            logger.exception("Failed to reserve the reload cooldown in Neon")
            raise DatabaseUnavailableError("Could not reserve the reload cooldown in Neon.") from exc
        if remaining > 0:
            raise ReloadCooldownError(remaining)

        cooldown_until = _utc_future_iso(self.cooldown_seconds)
        if self.store.redis_cache.is_configured():
            await self.store.redis_cache.set_cooldown(cooldown_until, self.cooldown_seconds)

        saved = await self.store.load(bypass_cache=True)
        existing_items = saved.get("items", [])

        ltp_map: dict[str, float] | None = None
        raw_disclosures: list[dict[str, Any]] = []
        company_profiles: list[dict[str, Any]] = []
        if clean_symbol:
            with_profile = getattr(self.fetcher, "fetch_symbol_with_profile", None)
            if callable(with_profile):
                fresh, ltp_map, profile = await with_profile(clean_symbol)
                if profile:
                    company_profiles.append(profile)
            else:
                fresh, ltp_map = await self.fetcher.fetch_symbol(clean_symbol)
        else:
            disc_res = await self.fetcher.fetch_disclosures()
            fresh = disc_res[0]
            if len(disc_res) >= 6:
                ltp_map = disc_res[5]
            if len(disc_res) >= 7:
                raw_disclosures = disc_res[6]

        merged = merge_announcements(
            existing_items, fresh, mark_live=True, ltp_map=ltp_map
        )
        if raw_disclosures:
            resolve_book_close_from_news(merged, raw_disclosures)

        _attach_profile_face_values(merged, company_profiles)

        last_updated = saved.get("last_updated")
        source = saved.get("source", "neon")
        total_companies = saved.get("total_companies", 0)
        was_saved = False
        ltps_changed = _ltp_by_symbol(merged) != _ltp_by_symbol(existing_items)
        if fresh or company_profiles or ltps_changed:
            snapshot_payload = {
                "last_updated": utc_now_iso(),
                "batch_cursor": saved.get("batch_cursor", 0),
                "total_companies": total_companies,
                "items": merged,
                "company_profiles": company_profiles,
            }
            updated = await self.store.save(snapshot_payload, update_cursor=False)
            last_updated = updated["last_updated"]
            source = updated["source"]
            total_companies = updated["total_companies"]
            was_saved = True

        return {
            "last_updated": last_updated,
            "reloaded_at": utc_now_iso(),
            "reloaded_symbol": clean_symbol,
            "live_count": len(fresh),
            "saved": was_saved,
            "source": source,
            "cooldown_seconds": self.cooldown_seconds,
            "cooldown_remaining_seconds": self.cooldown_seconds,
            "cooldown_until": cooldown_until,
            "total_companies": total_companies,
            "items": merged,
        }

    async def run_scheduled_update(self, batch_size: int = DEFAULT_BATCH_SIZE) -> dict[str, Any]:
        """Run a scheduled NEPSE batch and persist it only after a successful fetch."""
        saved = await self.store.load(bypass_cache=True)
        existing_items = saved.get("items", [])
        cursor = int(saved.get("batch_cursor", 0))

        batch_result = await self.fetcher.fetch_batch(cursor=cursor, batch_size=batch_size)
        fresh_items = batch_result.get("items", [])
        ltp_map = batch_result.get("ltp_map")
        total_companies = int(batch_result.get("total_companies", 0))

        if not fresh_items and batch_result.get("errors", 0) > 0:
            raise RuntimeError("NEPSE update returned no valid records; kept existing saved list.")

        merged = merge_announcements(
            existing_items, fresh_items, mark_live=False, ltp_map=ltp_map
        )
        raw_disclosures = batch_result.get("raw_disclosures") or []
        if raw_disclosures:
            resolve_book_close_from_news(merged, raw_disclosures)
        company_profiles = batch_result.get("company_profiles", [])
        _attach_profile_face_values(merged, company_profiles)
        updated = await self.store.save(
            {
                "last_updated": utc_now_iso(),
                "batch_cursor": batch_result.get("next_cursor", 0),
                "total_companies": total_companies,
                "items": merged,
                "company_profiles": company_profiles,
            },
            update_cursor=True,
        )
        return {
            "status": "updated",
            "last_updated": updated["last_updated"],
            "fetched_records": len(fresh_items),
            "total_items": len(merged),
            "next_cursor": updated["batch_cursor"],
            "total_companies": total_companies,
            "errors": batch_result.get("errors", 0),
            "company_profiles_saved": updated.get("company_profiles_saved", 0),
            "source": updated["source"],
        }
