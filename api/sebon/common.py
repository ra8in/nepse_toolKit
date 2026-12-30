"""Shared normalization, symbol generation, and SEBON PDF scraping helpers."""

from __future__ import annotations

import difflib
import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urljoin

logger = logging.getLogger("nepse.sebon")

SHARESANSAR_ANNOUNCEMENT_URL = "https://www.sharesansar.com/announcement"

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

KNOWN_SECTORS = [
    "Commercial Banks",
    "Commerical Banks",
    "Development Banks",
    "Developement Banks",
    "Finance",
    "Hotels and Tourism",
    "Hydropower",
    "Investment",
    "Life Insurance",
    "Manufacturing and Processing",
    "Manufacturing and processing",
    "Micro Finance",
    "Micro Insurance",
    "Non-Life Insurance",
    "Non -Life Insurance",
    "Others",
]

_STOP_WORDS = {
    "limited",
    "ltd",
    "pvt",
    "private",
    "company",
    "co",
    "nepal",
    "the",
    "of",
    "and",
    "plc",
    "inc",
    "public",
    "corporation",
    "corp",
    "for",
}


@dataclass(frozen=True)
class PdfListing:
    """Metadata discovered from a SEBON listing page table row."""

    url: str
    title: str
    published_date: str


def clean(val: Any) -> str:
    """Normalize a cell value to a clean single-line string."""
    if val is None:
        return ""
    s = str(val).replace("\n", " ").strip()
    if s in ("—", "–", "-", "None"):
        return ""
    return re.sub(r"\s+", " ", s)


def parse_number(val: Any) -> str:
    """Remove commas and whitespace from numeric strings like '1,200,000'."""
    if not val:
        return ""
    return re.sub(r"[\s,]", "", str(val))


def to_float_or_none(val: Any) -> float | None:
    """Convert cleaned numeric text to float, returning None if invalid or empty."""
    raw = parse_number(clean(val))
    if not raw:
        return None
    try:
        num = float(raw)
        return num if num == num else None
    except ValueError:
        return None


def calc_price(shares: str, amount: str, comp_name: str = "", rate: str = "") -> str:
    """Resolve issue price per share from explicit rate, amount/shares, or @price hint."""
    if rate:
        clean_r = parse_number(rate)
        if clean_r:
            try:
                r_val = float(clean_r)
                return str(int(r_val)) if r_val.is_integer() else str(round(r_val, 2))
            except ValueError:
                pass
    try:
        sq = float(parse_number(shares))
        ia = float(parse_number(amount))
        if sq > 0 and ia > 0:
            p = ia / sq
            return str(int(p)) if p.is_integer() else str(round(p, 2))
    except (ValueError, TypeError):
        pass
    if comp_name:
        m = re.search(r"@\s*(\d+(?:\.\d+)?)", comp_name)
        if m:
            return m.group(1)
    return "100"


def format_percent(val: Any) -> str:
    """Normalize percentage strings (e.g., '35%' -> '0.35')."""
    if not val:
        return ""
    s = str(val).replace("%", "").strip()
    try:
        f = float(s)
        if f > 1.0:
            f = f / 100.0
        return str(round(f, 4))
    except ValueError:
        return clean(val)


def format_date(val: Any) -> str:
    """Normalize date strings like '2082/08/10' to '2082-08-10'."""
    if not val:
        return ""
    return clean(val).replace("/", "-")


def normalize_sector(name: str) -> str:
    """Standardize sector naming across SEBON PDFs."""
    lower = (name or "").lower().strip()
    if not lower:
        return "Others"
    if "commerical" in lower or "commercial" in lower:
        return "Commercial Banks"
    if "developement" in lower or "development" in lower:
        return "Development Banks"
    if "manufacturing" in lower:
        return "Manufacturing and Processing"
    if "non -life" in lower or "non-life" in lower or "non life" in lower:
        return "Non-Life Insurance"
    if "micro finance" in lower or "microfinance" in lower:
        return "Micro Finance"
    if "micro insurance" in lower:
        return "Micro Insurance"
    if "life insurance" in lower:
        return "Life Insurance"
    if "investment" in lower:
        return "Investment"
    if "hotels" in lower or "tourism" in lower:
        return "Hotels and Tourism"
    if "hydro" in lower:
        return "Hydropower"
    if "finance" in lower:
        return "Finance"
    if "other" in lower:
        return "Others"
    return clean(name) or "Others"


def find_sector_in_text(text: str) -> str | None:
    """Detect a known sector name in PDF text bounding boxes."""
    if not text:
        return None
    for sec in KNOWN_SECTORS:
        if re.search(r"\b" + re.escape(sec) + r"\b", text, re.IGNORECASE):
            return normalize_sector(sec)
    return None


def base_norm(name: str) -> str:
    """Strip parentheses/brackets and punctuation for fuzzy company-name matching."""
    s = re.sub(r"\[.*?\]", "", name or "")
    s = re.sub(r"\(.*?\)", "", s)
    return re.sub(r"[^a-zA-Z0-9]", "", s).lower()


def clean_company_name(name: str) -> str:
    """Strip parenthetical, bracketed, and malformed trailing notes from SEBON company names."""
    if not name:
        return ""
    s = str(name)
    s = re.sub(r"\s*\([^)]*\)", "", s)
    s = re.sub(r"\s*\[[^\]]*\]", "", s)
    # Handle SEBON rows with trailing unclosed notes like "Company Ltd. (For QII...) The price range is..."
    s = re.sub(r"\s+the\s+price\s+range\b.*$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*\(.*$", "", s)
    return re.sub(r"\s+", " ", s).strip()


def _normalize_for_symbol_match(name: str) -> str:
    """Normalize company name (and Ltd/Limited variants) for exact ShareSansar matching."""
    s = clean_company_name(name).casefold()
    s = re.sub(r"\blimted\b", "limited", s)
    s = re.sub(r"\bltd\b\.?", "limited", s)
    s = re.sub(r"\bco\b\.?", "company", s)
    s = re.sub(r"\bpvt\b\.?", "private", s)
    s = s.replace("&", " and ")
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _symbol_stem(name: str) -> str:
    """Strip legal suffixes and punctuation to match spelling/spacing variants accurately."""
    s = _normalize_for_symbol_match(name)
    s = re.sub(r"\b(limited|private|company|plc|inc|corp|corporation)\b", " ", s)
    s = re.sub(r"\band\b", " ", s)
    s = re.sub(r"\bone\b", "1", s)
    s = re.sub(r"\baspatal\b", "hospital", s)
    return re.sub(r"[^a-z0-9]+", "", s)


def extract_sharesansar_company_lookup(page_html: str) -> dict[str, str]:
    """Extract normalized company-name -> official symbol mapping from ShareSansar cmpjson."""
    match = re.search(r"\bvar\s+cmpjson\s*=\s*(\[.*?\])\s*;", page_html, re.DOTALL)
    if not match:
        return {}
    try:
        companies = json.loads(match.group(1))
    except json.JSONDecodeError:
        return {}

    by_name: dict[str, str] = {}
    for company in companies:
        name = " ".join(str(company.get("companyname") or "").split())
        symbol = str(company.get("symbol") or "").strip().upper()
        if not name or not symbol:
            continue
        by_name[base_norm(name)] = symbol
        by_name[_normalize_for_symbol_match(name)] = symbol
    return by_name


def fetch_sharesansar_company_lookup(timeout: int = 20) -> dict[str, str]:
    """Fetch official company-name -> symbol lookup from ShareSansar."""
    import requests

    try:
        resp = requests.get(
            SHARESANSAR_ANNOUNCEMENT_URL,
            headers={"User-Agent": USER_AGENT},
            timeout=timeout,
        )
        resp.raise_for_status()
        lookup = extract_sharesansar_company_lookup(resp.text)
        logger.info("Loaded %d ShareSansar company name keys", len(lookup))
        return lookup
    except Exception as exc:
        logger.warning("Failed to fetch ShareSansar company lookup: %s", exc)
        return {}


def _fallback_symbol(name: str) -> str:
    """Build a short deterministic ticker-style fallback when ShareSansar has no match yet."""
    cleaned = clean_company_name(name)
    cleaned = re.sub(r"[^a-zA-Z0-9\s]", " ", cleaned)
    tokens = [t.upper() for t in cleaned.split() if t.lower() not in _STOP_WORDS]
    if not tokens:
        tokens = [t.upper() for t in cleaned.split() if t]
    if not tokens:
        return ""
    if len(tokens) == 1:
        return tokens[0][:6]
    initials = "".join(t[0] for t in tokens)
    if len(initials) >= 3:
        return initials[:6]
    return (tokens[0][:3] + tokens[1][:2])[:6]


def resolve_symbol_from_lookup(
    company_name: str,
    known_symbols: dict[str, str],
    *,
    _stem_index: dict[str, str] | None = None,
    allow_fallback: bool = True,
) -> str:
    """
    Resolve official symbol from ShareSansar/DB lookup first.

    If not matched yet and `allow_fallback` is True, generates a deterministic
    temporary symbol; future syncs overwrite it automatically once ShareSansar adds it.
    """
    cleaned = clean_company_name(company_name)
    if known_symbols and cleaned:
        norm_compact = base_norm(cleaned)
        if norm_compact and norm_compact in known_symbols:
            return known_symbols[norm_compact].upper()
        norm_words = _normalize_for_symbol_match(cleaned)
        if norm_words:
            if norm_words in known_symbols:
                return known_symbols[norm_words].upper()
            norm_words_compact = re.sub(r"\s+", "", norm_words)
            if norm_words_compact in known_symbols:
                return known_symbols[norm_words_compact].upper()

        # Stem + high-confidence fuzzy match against ShareSansar/DB names
        stem = _symbol_stem(cleaned)
        if stem:
            stem_index = (
                _stem_index
                if _stem_index is not None
                else {st: sym for k, sym in known_symbols.items() if (st := _symbol_stem(k))}
            )
            if stem in stem_index:
                return stem_index[stem].upper()
            if len(stem) >= 6:
                best = difflib.get_close_matches(stem, stem_index.keys(), n=1, cutoff=0.84)
                if best:
                    return stem_index[best[0]].upper()

    return _fallback_symbol(cleaned) if allow_fallback else ""


def generate_symbols_batch(
    names: list[str],
    known_symbols: dict[str, str] | None = None,
) -> list[str]:
    """
    Match company names against authoritative ShareSansar / DB symbol lookup.

    Falls back to a deterministic temporary symbol if not found yet; future syncs
    automatically replace it with the official ShareSansar symbol once available.
    """
    known = known_symbols or {}
    stem_index = {st: sym for k, sym in known.items() if (st := _symbol_stem(k))}
    return [
        resolve_symbol_from_lookup(raw_name, known, _stem_index=stem_index, allow_fallback=True)
        for raw_name in names
    ]


def scrape_latest_pdf_listing(
    page_url: str,
    *,
    row_matcher: Callable[[str, list[str]], bool],
    timeout: int = 30,
) -> PdfListing | None:
    """
    Scrape a SEBON listing page table for the latest matching PDF row.

    Extracts the PDF URL, title, and published date so callers can check
    whether a new file/date arrived before downloading or parsing the PDF.
    """
    import requests
    from bs4 import BeautifulSoup

    headers = {"User-Agent": USER_AGENT}
    try:
        resp = requests.get(page_url, headers=headers, timeout=timeout)
        resp.raise_for_status()
    except Exception as exc:
        logger.warning("Error fetching SEBON page %s: %s", page_url, exc)
        return None

    soup = BeautifulSoup(resp.text, "html.parser")
    for table in soup.find_all("table"):
        header_cells = [th.get_text(strip=True).lower() for th in table.find_all("th")]
        date_idx = next((i for i, h in enumerate(header_cells) if "date" in h), None)
        title_idx = next((i for i, h in enumerate(header_cells) if "title" in h), 0)

        for row in table.find_all("tr"):
            tds = row.find_all("td")
            if not tds:
                continue
            row_text = row.get_text(" ", strip=True)
            if not row_matcher(row_text.lower(), header_cells):
                continue

            for a_tag in row.find_all("a", href=True):
                href = a_tag["href"].strip()
                if href.lower().endswith(".pdf") and "uploads" in href.lower():
                    full_url = urljoin(page_url, href)
                    title = (
                        clean(tds[title_idx].get_text(" ", strip=True))
                        if title_idx < len(tds)
                        else clean(tds[0].get_text(" ", strip=True))
                    )
                    pub_date = ""
                    if date_idx is not None and date_idx < len(tds):
                        pub_date = format_date(tds[date_idx].get_text(" ", strip=True))
                    if not pub_date:
                        # Fallback: look for YYYY-MM-DD / YYYY/MM/DD in row text
                        m = re.search(r"(\d{4}[-/]\d{1,2}[-/]\d{1,2})", row_text)
                        if m:
                            pub_date = format_date(m.group(1))
                    return PdfListing(url=full_url, title=title, published_date=pub_date)

    logger.info("No matching PDF link found on %s", page_url)
    return None


def download_pdf(url: str, save_path: str, *, timeout: int = 60) -> bool:
    """Download a remote PDF to `save_path`."""
    import requests

    try:
        resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
        resp.raise_for_status()
        with open(save_path, "wb") as handle:
            handle.write(resp.content)
        return True
    except Exception as exc:
        logger.warning("Failed to download SEBON PDF %s: %s", url, exc)
        return False
