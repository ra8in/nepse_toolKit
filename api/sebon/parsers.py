"""Pure PDF table parsers for SEBON IPO Pipeline, Stage Pipeline, and Approved PDFs."""

from __future__ import annotations

import re
from typing import Any

from api.sebon.common import (
    base_norm,
    calc_price,
    clean,
    find_sector_in_text,
    format_date,
    format_percent,
    generate_symbols_batch,
    normalize_sector,
    parse_number,
)

# ── Approved PDF columns (15) ────────────────────────────────────────────────
_APP_SN = 0
_APP_COMPANY = 1
_APP_SECTOR = 2
_APP_FROM = 3
_APP_TO = 4
_APP_SHARE_REG = 5
_APP_RATE = 6
_APP_AMT_REG = 7
_APP_PUB_SIZE = 8
_APP_PUB_AMT = 9
_APP_PUB_PERCENT = 10
_APP_PROMOTER_SHARE = 11
_APP_PROMOTER_PERCENT = 12
_APP_MANAGER = 13
_APP_DATE = 14
_APP_NUM_COLS = 15

# ── Pipeline PDF columns (10) ────────────────────────────────────────────────
_PIPE_SN = 0
_PIPE_COMPANY = 1
_PIPE_TYPE = 2
_PIPE_SHARES = 3
_PIPE_AMOUNT = 4
_PIPE_MANAGER = 5
_PIPE_APP_DATE = 6
_PIPE_REMARKS = 9

# ── Stage Pipeline PDF columns (14) ──────────────────────────────────────────
_STAGE_SN = 0
_STAGE_COMPANY = 1
_STAGE_SECTOR = 2
_STAGE_ISSUE_TYPE = 3
_STAGE_SHARES = 4
_STAGE_AMOUNT = 5
_STAGE_MANAGER = 6
_STAGE_APP_DATE = 7
_STAGE_COMMENT_DATE = 8
_STAGE_REPLY_DATE = 9
_STAGE_REMARKS = 10
_STAGE_NOTES = 11
_STAGE_NET_WORTH = 12
_STAGE_COD = 13
_STAGE_NUM_COLS = 14

FINAL_STAGE_NUMBER = 6
FINAL_STAGE_NAME = "Final Review"

STAGE_HEADER_RE = re.compile(
    r"Stage\s+(\d+):\s+(.+?)\s+\((\d+)\s+applications?\)",
    re.IGNORECASE,
)
AS_ON_RE = re.compile(r"As\s+on\s+([\d/.-]+)", re.IGNORECASE)
FISCAL_YEAR_RE = re.compile(r"Fiscal\s+Year\s+([\d/.-]+)", re.IGNORECASE)


def parse_ipo_approved_pdf(
    pdf_path: str,
    *,
    known_symbols: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Parse SEBON IPO Approved PDF into normalized company entries."""
    import pdfplumber

    items: list[dict[str, Any]] = []
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            tables = page.extract_tables() or []
            for table in tables:
                for row in table:
                    if not row or all(c is None or str(c).strip() == "" for c in row):
                        continue
                    row = list(row) + [""] * max(0, _APP_NUM_COLS - len(row))
                    sn_raw = clean(row[_APP_SN])

                    if re.search(r"Sub-total|Grand\s+Total|Total", sn_raw, re.IGNORECASE):
                        continue
                    if sn_raw in ("S.N", "S.N."):
                        continue
                    if not re.match(r"^\d+$", sn_raw):
                        continue

                    comp_name = clean(row[_APP_COMPANY])
                    shares_reg = parse_number(clean(row[_APP_SHARE_REG]))
                    rate_val = clean(row[_APP_RATE])
                    amt_reg = parse_number(clean(row[_APP_AMT_REG]))
                    pub_size = parse_number(clean(row[_APP_PUB_SIZE]))
                    pub_amt = parse_number(clean(row[_APP_PUB_AMT]))
                    price = calc_price(pub_size, pub_amt, comp_name, rate_val)
                    pub_percent = format_percent(row[_APP_PUB_PERCENT])
                    promoter_reg = parse_number(clean(row[_APP_PROMOTER_SHARE]))
                    prom_percent = format_percent(row[_APP_PROMOTER_PERCENT])
                    manager = clean(row[_APP_MANAGER])
                    app_date = format_date(row[_APP_DATE])
                    sector = normalize_sector(clean(row[_APP_SECTOR]) or "Others")

                    items.append(
                        {
                            "sn": sn_raw,
                            "symbol": "",
                            "company_name": comp_name,
                            "company_key": base_norm(comp_name),
                            "sector": sector,
                            "from_label": clean(row[_APP_FROM]),
                            "to_label": clean(row[_APP_TO]),
                            "shares_registered": shares_reg,
                            "rate": price,
                            "amount_registered": amt_reg,
                            "public_issue_size": pub_size,
                            "public_issue_amount": pub_amt,
                            "public_issue_percent": pub_percent,
                            "promoter_shares": promoter_reg,
                            "promoter_percent": prom_percent,
                            "issue_manager": manager,
                            "approval_date": app_date,
                        }
                    )

    names = [c["company_name"].split("(")[0].strip() for c in items]
    symbols = generate_symbols_batch(names, known_symbols=known_symbols)
    for item, sym in zip(items, symbols):
        item["symbol"] = sym

    return {"as_on": "", "fiscal_year": "", "items": items}


def parse_ipo_pipeline_pdf(
    pdf_path: str,
    *,
    known_symbols: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Parse SEBON 'List of Applications for IPO' PDF into normalized flat items."""
    import pdfplumber

    items: list[dict[str, Any]] = []
    current_sector = "Others"

    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            tables = page.find_tables() or []
            for table in tables:
                top = table.bbox[1]
                above_bbox = (0, max(0, top - 45), page.width, top)
                txt_above = page.crop(above_bbox).extract_text() or ""
                sec_above = find_sector_in_text(txt_above)
                if sec_above:
                    current_sector = sec_above

                for row in table.extract():
                    if not row or all(c is None or str(c).strip() == "" for c in row):
                        continue
                    row = list(row) + [""] * max(0, 10 - len(row))
                    sn_raw = clean(row[_PIPE_SN])

                    if re.search(r"Sub-total|Grand\s+Total|Total", sn_raw, re.IGNORECASE):
                        continue
                    if sn_raw in ("S.N", "S.N."):
                        continue
                    if not re.match(r"^\d+$", sn_raw):
                        continue

                    comp_name = clean(row[_PIPE_COMPANY])
                    issue_type = clean(row[_PIPE_TYPE])
                    shares = parse_number(clean(row[_PIPE_SHARES]))
                    amount = parse_number(clean(row[_PIPE_AMOUNT]))
                    manager = clean(row[_PIPE_MANAGER])
                    app_date = format_date(row[_PIPE_APP_DATE])
                    remarks = clean(row[_PIPE_REMARKS])
                    price = calc_price(shares, amount, comp_name)

                    items.append(
                        {
                            "sn": sn_raw,
                            "symbol": "",
                            "company_name": comp_name,
                            "company_key": base_norm(comp_name),
                            "sector": current_sector,
                            "issue_type": issue_type,
                            "stage_number": None,
                            "stage_name": "",
                            "share_quantity": shares,
                            "issue_amount": amount,
                            "price": price,
                            "issue_manager": manager,
                            "application_date": app_date,
                            "comment_date": "",
                            "reply_date": "",
                            "remarks": remarks,
                            "circular_notes": "",
                            "net_worth_per_share": "",
                            "cod": "",
                        }
                    )

                bottom = table.bbox[3]
                below_bbox = (0, bottom, page.width, min(page.height, bottom + 45))
                txt_below = page.crop(below_bbox).extract_text() or ""
                sec_below = find_sector_in_text(txt_below)
                if sec_below:
                    current_sector = sec_below

    names = [c["company_name"].split("(")[0].strip() for c in items]
    symbols = generate_symbols_batch(names, known_symbols=known_symbols)
    for item, sym in zip(items, symbols):
        item["symbol"] = sym

    return {"as_on": "", "fiscal_year": "", "items": items}


def ensure_final_stage(stages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep Stage 6 (Final Review) present even when SEBON omits it for 0 applications."""
    if not any(s.get("stage_number") == FINAL_STAGE_NUMBER for s in stages):
        stages.append(
            {
                "stage_number": FINAL_STAGE_NUMBER,
                "stage_name": FINAL_STAGE_NAME,
                "total_applications": 0,
            }
        )
    return sorted(stages, key=lambda s: int(s.get("stage_number") or 0))


def parse_ipo_stage_pdf(
    pdf_path: str,
    *,
    known_symbols: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Parse SEBON IPO Stage-wise PDF into normalized metadata, stages, and items."""
    import pdfplumber

    as_on = ""
    fiscal_year = ""
    stages: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []
    current_stage: dict[str, Any] | None = None

    with pdfplumber.open(pdf_path) as pdf:
        if pdf.pages:
            page1_text = pdf.pages[0].extract_text() or ""
            m_as_on = AS_ON_RE.search(page1_text)
            if m_as_on:
                as_on = format_date(m_as_on.group(1))
            m_fy = FISCAL_YEAR_RE.search(page1_text)
            if m_fy:
                fiscal_year = clean(m_fy.group(1))

        for page in pdf.pages:
            tables = page.extract_tables() or []
            for table in tables:
                for row in table:
                    if not row or all(c is None or str(c).strip() == "" for c in row):
                        continue
                    row = list(row) + [""] * max(0, _STAGE_NUM_COLS - len(row))
                    sn_raw = clean(row[_STAGE_SN])

                    stage_match = STAGE_HEADER_RE.search(sn_raw)
                    if stage_match:
                        current_stage = {
                            "stage_number": int(stage_match.group(1)),
                            "stage_name": stage_match.group(2).strip(),
                            "total_applications": int(stage_match.group(3)),
                        }
                        stages.append(current_stage)
                        continue

                    if re.search(r"Sub-total|Grand\s+Total|Total", sn_raw, re.IGNORECASE):
                        continue
                    if sn_raw in ("S.N", "S.N."):
                        continue

                    if current_stage and re.match(r"^\d+$", sn_raw):
                        comp_name = clean(row[_STAGE_COMPANY])
                        shares_raw = clean(row[_STAGE_SHARES])
                        amount_raw = clean(row[_STAGE_AMOUNT])
                        items.append(
                            {
                                "sn": sn_raw,
                                "symbol": "",
                                "company_name": comp_name,
                                "company_key": base_norm(comp_name),
                                "sector": normalize_sector(clean(row[_STAGE_SECTOR]) or "Others"),
                                "issue_type": clean(row[_STAGE_ISSUE_TYPE]),
                                "stage_number": current_stage["stage_number"],
                                "stage_name": current_stage["stage_name"],
                                "share_quantity": parse_number(shares_raw),
                                "issue_amount": parse_number(amount_raw),
                                "price": calc_price(shares_raw, amount_raw, comp_name),
                                "issue_manager": clean(row[_STAGE_MANAGER]),
                                "application_date": format_date(row[_STAGE_APP_DATE]),
                                "comment_date": format_date(row[_STAGE_COMMENT_DATE]),
                                "reply_date": format_date(row[_STAGE_REPLY_DATE]),
                                "remarks": clean(row[_STAGE_REMARKS]),
                                "circular_notes": clean(row[_STAGE_NOTES]),
                                "net_worth_per_share": parse_number(clean(row[_STAGE_NET_WORTH])),
                                "cod": clean(row[_STAGE_COD]),
                            }
                        )

    stages = ensure_final_stage(stages)

    names = [c["company_name"].split("(")[0].strip() for c in items]
    symbols = generate_symbols_batch(names, known_symbols=known_symbols)
    for item, sym in zip(items, symbols):
        item["symbol"] = sym

    return {
        "as_on": as_on,
        "fiscal_year": fiscal_year,
        "stages": stages,
        "items": items,
    }


def merge_stage_and_pipeline(
    stage_items: list[dict[str, Any]],
    pipeline_items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """
    Merge stage-wise items (primary, richest data) with general pipeline items.

    Any company present in the general pipeline list but missing from stage-wise
    is appended so nothing is lost; existing stage items only fill blank fields.
    """
    merged: list[dict[str, Any]] = []
    by_key: dict[str, dict[str, Any]] = {}

    for item in stage_items:
        copy = dict(item)
        key = copy.get("company_key") or base_norm(copy.get("company_name", ""))
        merged.append(copy)
        if key:
            by_key[key] = copy

    fill_fields = (
        "sector",
        "issue_type",
        "share_quantity",
        "issue_amount",
        "price",
        "issue_manager",
        "application_date",
        "remarks",
    )
    for p_item in pipeline_items:
        key = p_item.get("company_key") or base_norm(p_item.get("company_name", ""))
        existing = by_key.get(key) if key else None
        if existing is not None:
            for field in fill_fields:
                if not existing.get(field) and p_item.get(field):
                    existing[field] = p_item[field]
        else:
            copy = dict(p_item)
            merged.append(copy)
            if key:
                by_key[key] = copy

    return merged
