"""Accurate ShareSansar public issue extractor (IPO/FPO opening dates by category)."""

from __future__ import annotations

import logging
import re
from datetime import datetime
from html import unescape
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin

import requests
from nepalify import BSDate, ad_to_bs, parse_date as parse_nepali_date

from api.sebon.common import (
    SHARESANSAR_ANNOUNCEMENT_URL,
    USER_AGENT,
    clean_company_name,
    extract_sharesansar_company_lookup,
    resolve_symbol_from_lookup,
)

logger = logging.getLogger("nepse.sebon.announcements")

_BS_MONTHS = {
    "baisakh", "baishakh", "jestha", "jeth", "ashadh", "asar", "shrawan",
    "sawan", "bhadra", "ashwin", "aswin", "kartik", "mangsir",
    "mangshir", "poush", "paush", "magh", "falgun", "fagun", "chaitra",
}
_AD_MONTHS = {
    "january", "february", "march", "april", "may", "june", "july", "august",
    "september", "october", "november", "december", "jan", "feb", "mar", "apr",
    "jun", "jul", "aug", "sep", "oct", "nov", "dec",
}


class _AnnouncementHTMLParser(HTMLParser):
    """Read announcement cards and pagination next link from ShareSansar HTML."""

    _VOID_TAGS = {
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr",
    }

    def __init__(self, base_url: str):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.announcements: list[dict[str, str]] = []
        self.next_url: str | None = None

        self._item: dict[str, str] | None = None
        self._item_depth = 0
        self._capture_tag: str | None = None
        self._capture_field: str | None = None
        self._capture_text: list[str] = []
        self._tag_context: list[tuple[str, bool]] = []
        self._pagination_link: dict[str, str] | None = None

    @staticmethod
    def _classes(attrs: dict[str, str | None]) -> set[str]:
        return set((attrs.get("class") or "").split())

    def handle_starttag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        attrs = dict(attrs_list)
        classes = self._classes(attrs)

        parent_is_pagination = any(is_pag for _, is_pag in self._tag_context)
        is_pagination = parent_is_pagination or "pagination" in classes
        if tag not in self._VOID_TAGS:
            self._tag_context.append((tag, is_pagination))

        if tag == "a" and is_pagination:
            self._pagination_link = {
                "href": attrs.get("href") or "",
                "rel": attrs.get("rel") or "",
                "aria_label": attrs.get("aria-label") or "",
                "class": attrs.get("class") or "",
                "text": "",
            }

        if self._item is None and tag == "div" and "featured-news-list" in classes:
            self._item = {"title": "", "announcement_date": "", "url": ""}
            self._item_depth = 1
            return

        if self._item is not None:
            if tag not in self._VOID_TAGS:
                self._item_depth += 1

            if tag == "a" and not self._item["url"]:
                self._item["url"] = urljoin(self.base_url, attrs.get("href") or "")
            elif tag == "h4" and "featured-announcement-title" in classes:
                self._capture_tag = tag
                self._capture_field = "title"
                self._capture_text = []
                if attrs.get("title"):
                    self._item["title"] = attrs["title"] or ""
            elif tag == "span" and "text-org" in classes:
                self._capture_tag = tag
                self._capture_field = "announcement_date"
                self._capture_text = []

    def handle_endtag(self, tag: str) -> None:
        if self._pagination_link is not None and tag == "a":
            link = self._pagination_link
            label = link["text"].strip().lower()
            next_markers = {"next", "›", "»", ">", "→"}
            if link["href"] and (
                "next" in link["rel"].lower().split()
                or "next" in link["aria_label"].lower()
                or "next" in link["class"].lower().split()
                or label in next_markers
            ):
                self.next_url = urljoin(self.base_url, link["href"])
            self._pagination_link = None

        if self._item is not None:
            if self._capture_tag == tag:
                value = " ".join("".join(self._capture_text).split())
                if value:
                    self._item[self._capture_field or ""] = value
                self._capture_tag = None
                self._capture_field = None
                self._capture_text = []

            if tag not in self._VOID_TAGS:
                self._item_depth -= 1
            if self._item_depth <= 0:
                if self._item["title"] and self._item["url"]:
                    self.announcements.append(self._item)
                self._item = None
                self._item_depth = 0

        for index in range(len(self._tag_context) - 1, -1, -1):
            if self._tag_context[index][0] == tag:
                del self._tag_context[index:]
                break

    def handle_data(self, data: str) -> None:
        if self._capture_tag is not None:
            self._capture_text.append(data)
        if self._pagination_link is not None:
            self._pagination_link["text"] += data


def _date_to_bs_iso(date_text: str) -> str:
    """Convert a displayed AD or BS date string to BS YYYY-MM-DD."""
    text = (date_text or "").strip()
    if not text:
        return ""
    for fmt in (
        "%A, %B %d, %Y", "%B %d, %Y", "%A, %b %d, %Y", "%b %d, %Y",
        "%Y-%m-%d", "%Y/%m/%d",
    ):
        try:
            ad_date = datetime.strptime(text, fmt).date()
            if ad_date.year >= 2050:
                return ad_date.strftime("%Y-%m-%d")
            y, m, d = ad_to_bs(ad_date.year, ad_date.month, ad_date.day)
            return BSDate(y, m, d).strftime("%Y-%m-%d")
        except ValueError:
            pass
    try:
        bs_date = parse_nepali_date(text.replace("/", "-"))
        if bs_date.year >= 2050:
            return bs_date.strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        pass
    return ""


def _parse_issue_date(value: str, calendar: str) -> str | None:
    cleaned = re.sub(r"(?<=\d)(?:st|nd|rd|th)\b", "", value.strip(), flags=re.IGNORECASE)
    cleaned = re.sub(r"[,\s]+", " ", cleaned)
    if calendar == "BS":
        try:
            return parse_nepali_date(cleaned).strftime("%Y-%m-%d")
        except (TypeError, ValueError):
            return None
    for fmt in ("%d %B %Y", "%B %d %Y", "%d %b %Y", "%b %d %Y", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            ad_date = datetime.strptime(cleaned, fmt).date()
            y, m, d = ad_to_bs(ad_date.year, ad_date.month, ad_date.day)
            return BSDate(y, m, d).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return None


def extract_issue_dates(message: str) -> tuple[str | None, str | None]:
    """Extract opening & closing dates from announcement text and normalize to BS YYYY-MM-DD."""
    if not message:
        return None, None

    numeric = re.search(
        r"\bfrom\s+(20\d{2}[-/]\d{1,2}[-/]\d{1,2})\s+to\s+(20\d{2}[-/]\d{1,2}[-/]\d{1,2})\b",
        message,
        re.IGNORECASE,
    )
    if numeric:
        o_raw, c_raw = numeric.groups()
        o_cal = "BS" if int(o_raw[:4]) >= 2050 else "AD"
        c_cal = "BS" if int(c_raw[:4]) >= 2050 else "AD"
        return (
            _parse_issue_date(o_raw.replace("/", "-"), o_cal),
            _parse_issue_date(c_raw.replace("/", "-"), c_cal),
        )

    # Pattern: "from Poush 10 to 14, 2083" or "from Poush 10, 2083 to Poush 14, 2083"
    month_first = re.search(
        r"\bfrom\s+([A-Za-z]+)\s+(\d{1,2}(?:st|nd|rd|th)?)(?:,?\s+(20\d{2}))?\s+to\s+"
        r"(?:([A-Za-z]+)\s+)?(\d{1,2}(?:st|nd|rd|th)?)(?:,?\s+(20\d{2}))?\b",
        message,
        re.IGNORECASE,
    )
    if month_first:
        o_m, o_d, o_y, c_m, c_d, c_y = month_first.groups()
        c_m = c_m or o_m
        o_y = o_y or c_y
        c_y = c_y or o_y
        if o_m.casefold() in _BS_MONTHS and c_m.casefold() in _BS_MONTHS:
            cal = "BS"
        elif o_m.casefold() in _AD_MONTHS and c_m.casefold() in _AD_MONTHS:
            cal = "AD"
        else:
            cal = ""
        if cal and o_y and c_y:
            return (
                _parse_issue_date(f"{o_d} {o_m} {o_y}", cal),
                _parse_issue_date(f"{c_d} {c_m} {c_y}", cal),
            )

    ordinal = re.search(
        r"\bfrom\s+(\d{1,2}(?:st|nd|rd|th)?)(?:\s+([A-Za-z]+))?"
        r"(?:,?\s+(20\d{2}))?\s+to\s+"
        r"(\d{1,2}(?:st|nd|rd|th)?)(?:\s+([A-Za-z]+))?"
        r"(?:,?\s+(20\d{2}))?\b",
        message,
        re.IGNORECASE,
    )
    if not ordinal:
        return None, None

    o_d, o_m, o_y, c_d, c_m, c_y = ordinal.groups()
    o_m = o_m or c_m
    c_m = c_m or o_m
    if not o_m or not c_m:
        return None, None
    shared_y = o_y or c_y
    o_y = o_y or shared_y
    c_y = c_y or shared_y
    if o_m.casefold() in _BS_MONTHS and c_m.casefold() in _BS_MONTHS:
        cal = "BS"
    elif o_m.casefold() in _AD_MONTHS and c_m.casefold() in _AD_MONTHS:
        cal = "AD"
    else:
        return None, None

    return (
        _parse_issue_date(f"{o_d} {o_m} {o_y}", cal) if o_y else None,
        _parse_issue_date(f"{c_d} {c_m} {c_y}", cal) if c_y else None,
    )


def detect_issue_type(message: str, category_tag: str | None = None) -> str:
    """Detect normalized issue type ('ipo', 'fpo', 'right', 'debenture', 'other')."""
    combined = f"{category_tag or ''} {message or ''}".lower()
    if re.search(r"\bfpo\b|further\s+public\s+offering", combined):
        return "fpo"
    if re.search(r"\bright\s+shares?\b|\brights?\s+issue\b", combined):
        return "right"
    if re.search(r"\bdebentures?\b", combined):
        return "debenture"
    if re.search(r"\bipo\b|initial\s+public\s+offering", combined):
        return "ipo"
    return "other"


def extract_audience_groups(message: str) -> list[dict[str, Any]]:
    """Find distinct investor categories in order of appearance."""
    patterns = (
        (
            "foreign",
            r"\b(?:foreign\s+(?:nepalese\s+)?(?:employees?|workers?|migrants?|immigrants?|employment)"
            r"|migrant\s+workers?|overseas\s+nepalese)\b",
        ),
        ("local", r"\b(?:project[- ]affected|affected\s+locals?|locals?)\b"),
        ("general", r"\bgeneral\s+public\b"),
        ("promoters", r"\b(?:promoter\s+shareholders?|existing\s+promoters?)\b"),
        ("shareholders", r"\b(?:shareholders?|share\s+holders?)\b"),
        (
            "institutional",
            r"\b(?:qualified\s+institutional\s+investors?|qii|institutional\s+investors?)\b",
        ),
        ("policyholders", r"\bpolicyholders?\b"),
        ("depositors", r"\bdepositors?\b"),
        ("members", r"\bmembers?\b"),
        ("employees", r"\bemployees?\b"),
    )
    matches: list[tuple[int, int, str]] = []
    for cat, pat in patterns:
        matches.extend((m.start(), m.end(), cat) for m in re.finditer(pat, message, re.IGNORECASE))

    selected: list[tuple[int, int, str]] = []
    for cand in sorted(matches, key=lambda item: (item[0], -(item[1] - item[0]))):
        if any(cand[0] < end and cand[1] > start for start, end, _ in selected):
            continue
        selected.append(cand)
    selected.sort(key=lambda item: item[0])

    groups: list[dict[str, Any]] = []
    seen: set[str] = set()
    for start, end, cat in selected:
        if cat in seen:
            continue
        seen.add(cat)
        groups.append({"category": cat, "start": start, "end": end})
    return groups


def extract_unit_mentions(message: str) -> list[tuple[int, float]]:
    """Extract numeric unit counts with their positions in the message."""
    out: list[tuple[int, float]] = []
    for m in re.finditer(r"\b(\d[\d,]*(?:\.\d+)?)\s+units?\b", message, re.IGNORECASE):
        try:
            out.append((m.start(), float(m.group(1).replace(",", ""))))
        except ValueError:
            continue
    return out


def extract_location(message: str) -> str:
    m = re.search(
        r"\b(?:locals|residents|people)\s+of\s+(.+?)"
        r"(?=\s+from\s+(?:today|\d{1,2}(?:st|nd|rd|th)?|[A-Za-z]+\s+\d)\b"
        r"|\s+and\s+\d[\d,]*\s+units?\b|$)",
        message,
        re.IGNORECASE,
    )
    return " ".join(m.group(1).split()).strip(" ,.;") if m else ""


def is_public_issue_notice(message: str, issue_type: str, opening_date: str | None) -> bool:
    """Keep only offer-letter / date-bearing IPO, FPO, or Right notices."""
    if issue_type not in {"ipo", "fpo", "right"}:
        return False
    lower = (message or "").lower()
    if any(
        skip in lower
        for skip in (
            "allotment",
            "allotted",
            "agm",
            "dividend",
            "book close",
            "auction",
            "is closing",
            "is opening",
        )
    ):
        return False
    return bool(opening_date)


def _record_priority(rec: dict[str, Any]) -> tuple[int, int, str]:
    """Rank candidate records so the cleanest final row with dates wins."""
    has_open = 1 if rec.get("opening_date") else 0
    has_close = 1 if rec.get("closing_date") else 0
    ann_time = str(rec.get("announcement_time") or "")
    return (has_open, has_close, ann_time)


def consolidate_public_issues(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse multiple notices into one final row per (symbol, issue_type, issue_category)."""
    grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
    for rec in records:
        sym = str(rec.get("symbol") or "").strip().upper()
        itype = str(rec.get("issue_type") or "other").strip().lower()
        icat = str(rec.get("issue_category") or "other").strip().lower()
        if not sym:
            continue
        key = (sym, itype, icat)
        existing = grouped.get(key)
        if existing is None:
            grouped[key] = dict(rec)
            continue

        if _record_priority(rec) > _record_priority(existing):
            winner, other = dict(rec), existing
        else:
            winner, other = existing, rec

        for field in ("opening_date", "closing_date", "location", "announcement_time", "company_name"):
            if not winner.get(field) and other.get(field):
                winner[field] = other[field]
        if winner.get("units") is None and other.get("units") is not None:
            winner["units"] = other["units"]
        grouped[key] = winner

    return list(grouped.values())


class PublicIssueExtractor:
    """Fetch and parse IPO/FPO opening schedules from ShareSansar announcements."""

    def __init__(self, timeout: int = 25):
        self.session = requests.Session()
        self.timeout = timeout
        self.headers = {"User-Agent": USER_AGENT}
        self._lookup: dict[str, str] = {}

    def _fetch_detail_meta(self, url: str) -> tuple[str, str | None]:
        try:
            resp = self.session.get(url, headers=self.headers, timeout=self.timeout)
            resp.raise_for_status()
        except requests.RequestException:
            return "", None

        match = re.search(
            r'class=["\'][^"\']*\bfa-calendar\b[^"\']*["\'][^>]*>\s*</i>\s*([^<]+)',
            resp.text,
            re.IGNORECASE,
        )
        timestamp = " ".join(unescape(match.group(1)).split()) if match else ""
        t_match = re.search(r"\b\d{1,2}:\d{2}\s*[AP]M\b", timestamp, re.IGNORECASE)

        cat_matches = re.findall(
            r"<a\b(?=[^>]*\bclass=[\"'][^\"']*\btags\b[^\"']*[\"'])[^>]*>(.*?)</a\s*>",
            resp.text,
            re.IGNORECASE | re.DOTALL,
        )
        cats = [" ".join(unescape(re.sub(r"<[^>]+>", " ", v)).split()) for v in cat_matches]
        return (t_match.group(0) if t_match else ""), next((c for c in cats if c), None)

    def _resolve_company(self, title: str, fallback_symbol: str | None) -> tuple[str, str]:
        if fallback_symbol:
            company_part = re.match(
                r"^(.+?)\s+(?=(?:has|have|is|are|was|were|will|announced|published)\b)",
                title,
                re.IGNORECASE,
            )
            name = clean_company_name(company_part.group(1)) if company_part else fallback_symbol
            return name, fallback_symbol.upper()

        company_part = re.match(
            r"^(.+?)\s+(?=(?:has|have|is|are|was|were|will|announced|published)\b)",
            title,
            re.IGNORECASE,
        )
        raw_name = company_part.group(1).strip() if company_part else title[:80]
        clean_name = clean_company_name(raw_name)
        sym = resolve_symbol_from_lookup(clean_name, self._lookup, allow_fallback=False)
        return clean_name, sym

    def fetch_for_company(
        self,
        symbol: str,
        *,
        pages: int = 2,
        fetch_detail: bool = False,
    ) -> list[dict[str, Any]]:
        """Fetch IPO/FPO public issue notices for one symbol."""
        records: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        current_url = SHARESANSAR_ANNOUNCEMENT_URL

        for page_idx in range(pages):
            params = {"company": symbol.strip().upper()} if page_idx == 0 else None
            try:
                resp = self.session.get(
                    current_url,
                    params=params,
                    headers=self.headers,
                    timeout=self.timeout,
                )
                resp.raise_for_status()
            except requests.RequestException as exc:
                logger.warning("ShareSansar fetch failed for %s: %s", symbol, exc)
                break

            if not self._lookup:
                self._lookup = extract_sharesansar_company_lookup(resp.text)

            parser = _AnnouncementHTMLParser(resp.url)
            parser.feed(resp.text)
            if not parser.announcements:
                break

            for item in parser.announcements:
                url = item["url"]
                if url in seen_urls:
                    continue
                seen_urls.add(url)

                title = item["title"]
                opening_date, closing_date = extract_issue_dates(title)
                detail_time, detail_cat = ("", None)
                if fetch_detail:
                    detail_time, detail_cat = self._fetch_detail_meta(url)
                issue_type = detect_issue_type(title, detail_cat)
                if not is_public_issue_notice(title, issue_type, opening_date):
                    continue

                company_name, resolved_sym = self._resolve_company(title, symbol)
                if resolved_sym and resolved_sym != symbol.strip().upper():
                    continue

                ann_date = _date_to_bs_iso(item.get("announcement_date", ""))
                ann_time = f"{ann_date} {detail_time}".strip()

                default_cat = "shareholders" if issue_type == "right" else "general"
                groups = extract_audience_groups(title) or [{"category": default_cat, "start": 0}]
                units = extract_unit_mentions(title)
                group_units: list[float | None] = [None] * len(groups)
                for u_pos, u_qty in units:
                    closest = min(
                        range(len(groups)),
                        key=lambda idx: abs(int(groups[idx]["start"]) - u_pos),
                    )
                    group_units[closest] = u_qty

                loc = extract_location(title)
                for grp, u_qty in zip(groups, group_units):
                    cat = str(grp["category"])
                    records.append(
                        {
                            "symbol": symbol.strip().upper(),
                            "company_name": company_name,
                            "issue_type": issue_type,
                            "issue_category": cat,
                            "opening_date": opening_date or "",
                            "closing_date": closing_date or "",
                            "units": u_qty,
                            "location": loc if cat == "local" else "",
                            "announcement_time": ann_time,
                            "source_url": url,
                            "message": title,
                        }
                    )

            if not parser.next_url or parser.next_url == current_url:
                break
            current_url = parser.next_url

        return consolidate_public_issues(records)
