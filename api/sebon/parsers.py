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


# ── Shared Helpers for Right Share & FPO Parsers ─────────────────────────────

_RIGHT_APPROVED_VLINES = [13, 34, 126, 169, 200, 248, 305, 385, 450, 508, 550, 600]
_RIGHT_PIPELINE_VLINES = [13, 39, 134, 188, 240, 325, 438, 500, 550, 594, 645, 779]
_FPO_APPROVED_VLINES = [10, 31, 175, 225, 288, 345, 405, 435, 518, 595, 700, 785]
_FPO_PIPELINE_VLINES = [15, 41, 112, 138, 184, 205, 261, 318, 361, 400, 430, 595]

_RIGHT_SECTIONS = (
    "Under Preliminary Review",
    "Reviewed and Comment Sent",
    "Replied and Under Review",
)
_FPO_SECTIONS = (
    "Under Preliminary Review",
    "Reviewed and Comment Sent",
    "Replied and Under Review",
    "Waiting For Reply and Compliance",
)


def _normal_header(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", clean(value).lower())


def _is_ignored_sebon_row(row: list[str]) -> bool:
    joined = " ".join(row)
    return bool(
        re.search(r"\b(sub-?total|grand\s+total|total)\b", joined, re.IGNORECASE)
        or re.search(r"[\u0900-\u097F]", joined)
    )


def _section_in_row(row: list[str], sections: tuple[str, ...]) -> str | None:
    compact = re.sub(r"\s+", "", "".join(row)).lower()
    for section in sections:
        if re.sub(r"\s+", "", section).lower() in compact:
            return section
    return None


def _extract_band_tables(page: Any, vlines: list[int]) -> list[list[list[str]]]:
    """Fallback table extractor using row rects + explicit vertical column boundaries."""
    import bisect

    row_rects = sorted(
        (r for r in page.rects if r["width"] > page.width * 0.5 and 8 <= r["height"] <= 100),
        key=lambda r: r["top"],
    )
    bands: list[tuple[float, float]] = []
    for rect in row_rects:
        if not bands or abs(rect["top"] - bands[-1][0]) > 2:
            bands.append((rect["top"], rect["bottom"]))

    all_bands: list[tuple[float, float]] = []
    for idx, (top, bottom) in enumerate(bands):
        if idx > 0:
            prev_bottom = bands[idx - 1][1]
            if 8 <= top - prev_bottom <= 80:
                all_bands.append((prev_bottom, top))
        all_bands.append((top, bottom))

    words = page.extract_words()
    ncols = len(vlines) - 1
    rows: list[list[str]] = []
    for top, bottom in all_bands:
        band_words = [w for w in words if top - 1 <= (w["top"] + w["bottom"]) / 2 <= bottom + 1]
        cells: list[list[str]] = [[] for _ in range(ncols)]
        for word in sorted(band_words, key=lambda item: (round(item["top"] / 3), item["x0"])):
            cx = (word["x0"] + word["x1"]) / 2
            col = bisect.bisect_right(vlines, cx) - 1
            if 0 <= col < ncols:
                cells[col].append(word["text"])
        row = [" ".join(cell) for cell in cells]
        if any(row):
            rows.append(row)
    return [rows] if rows else []


def _extract_tables_with_header_check(
    page: Any,
    header_fn: Any,
    vlines: list[int],
    *,
    use_bands: bool = False,
    use_text_fallback: bool = False,
) -> list[list[Any]]:
    tables = page.extract_tables() or []
    for table in tables:
        for raw_row in table:
            detected = header_fn([clean(cell) for cell in (raw_row or [])])
            if "sn" in detected and "company" in detected:
                return tables

    if use_bands:
        return _extract_band_tables(page, vlines)

    explicit_tables = (
        page.extract_tables(
            {
                "vertical_strategy": "explicit",
                "explicit_vertical_lines": vlines,
                "horizontal_strategy": "lines",
            }
        )
        or []
    )
    for table in explicit_tables:
        for raw_row in table:
            detected = header_fn([clean(cell) for cell in (raw_row or [])])
            if "sn" in detected and "company" in detected:
                return explicit_tables

    if use_text_fallback:
        text_tables = (
            page.extract_tables({"vertical_strategy": "text", "horizontal_strategy": "text"}) or []
        )
        return text_tables or explicit_tables
    return explicit_tables


def _append_continuation_fields(
    company: dict[str, Any],
    row: list[str],
    mapping: dict[str, int],
    key_map: dict[str, str],
    *,
    join_trailing_remarks: bool = False,
) -> None:
    has_comment_cols = "comment_date" in mapping or "reply_date" in mapping
    for field, index in mapping.items():
        if field == "sn" or field not in key_map or index >= len(row):
            continue
        if join_trailing_remarks and field == "processing_status" and not has_comment_cols:
            addition = clean(" ".join(row[index:]))
        else:
            addition = row[index]
        if not addition:
            continue
        target_key = key_map[field]
        current = str(company.get(target_key) or "")
        if addition not in current:
            company[target_key] = f"{current} {addition}".strip()


def _right_approved_header_map(row: list[str]) -> dict[str, int]:
    if len(row) >= 11:
        first = _normal_header(row[0])
        if "sn" in first and "nameofcompany" in first and all(not clean(cell) for cell in row[1:]):
            return {
                "sn": 0,
                "company": 1,
                "sector": 2,
                "ratio": 3,
                "shares_before": 4,
                "shares_after": 5,
                "share_count": 6,
                "amount": 7,
                "manager": 8,
                "approval_date": 9,
                "remarks": 10,
            }
    mapping: dict[str, int] = {}
    for idx, cell in enumerate(row):
        h = _normal_header(cell)
        if h in {"sn", "serialno", "serialnumber"}:
            mapping["sn"] = idx
        elif "nameofcompany" in h or h == "companyname":
            mapping["company"] = idx
        elif h == "sector":
            mapping["sector"] = idx
        elif "ratio" in h:
            mapping["ratio"] = idx
        elif h.startswith("from"):
            mapping["shares_before"] = idx
        elif h.startswith("to"):
            mapping["shares_after"] = idx
        elif "noofshare" in h or "numberofshare" in h:
            mapping["share_count"] = idx
        elif "amountofissue" in h or h == "amount":
            mapping["amount"] = idx
        elif "issuemanager" in h or h == "manager":
            mapping["manager"] = idx
        elif "dateofapproval" in h or h.startswith("approval") or h == "dateof":
            mapping["approval_date"] = idx
        if "remark" in h:
            mapping["remarks"] = idx
    return mapping


def _right_pipeline_header_map(row: list[str]) -> dict[str, int]:
    mapping: dict[str, int] = {}
    for idx, cell in enumerate(row):
        h = _normal_header(cell)
        if h in {"sn", "serialno", "serialnumber"}:
            mapping["sn"] = idx
        elif "nameofcompany" in h or h == "companyname":
            mapping["company"] = idx
        elif h == "sector":
            mapping["sector"] = idx
        elif "ratio" in h:
            mapping["ratio"] = idx
        elif "noofshare" in h or "numberofshare" in h:
            mapping["share_count"] = idx
        elif "amountofissue" in h or h == "amount":
            mapping["amount"] = idx
        elif "issuemanager" in h or h == "manager":
            mapping["manager"] = idx
        elif "dateofapplication" in h or h == "applicationdate":
            mapping["application_date"] = idx
        elif "dateofcomment" in h or h == "commentdate":
            mapping["comment_date"] = idx
        elif "dateofreply" in h or h == "replydate":
            mapping["reply_date"] = idx
        elif "processingstatus" in h or h in {"remarks", "status"}:
            mapping["processing_status"] = idx
    return mapping


def _fpo_approved_header_map(row: list[str]) -> dict[str, int]:
    mapping: dict[str, int] = {}
    for idx, cell in enumerate(row):
        h = _normal_header(cell)
        if h in {"sn", "serialno", "serialnumber"}:
            mapping["sn"] = idx
        elif "nameofcompany" in h or h == "companyname":
            mapping["company"] = idx
        elif h == "sector":
            mapping["sector"] = idx
        elif h.startswith("from"):
            mapping["shares_before"] = idx
        elif h.startswith("to"):
            mapping["shares_after"] = idx
        elif "noofshare" in h or "numberofshare" in h:
            mapping["share_count"] = idx
        elif h in {"rate", "price"}:
            mapping["price"] = idx
        elif "amountofshare" in h:
            mapping["registered_amount"] = idx
        elif "publicissue" in h or "amountofissue" in h or h == "amount":
            mapping["amount"] = idx
        elif "issuemanager" in h or h == "manager":
            mapping["manager"] = idx
        elif "dateofapproval" in h or h.startswith("approval") or h == "dateof":
            mapping["approval_date"] = idx
        elif "remark" in h:
            mapping["remarks"] = idx
    return mapping


def _fpo_pipeline_header_map(row: list[str]) -> dict[str, int]:
    mapping: dict[str, int] = {}
    for idx, cell in enumerate(row):
        h = _normal_header(cell)
        if h in {"sn", "serialno", "serialnumber"}:
            mapping["sn"] = idx
        elif "nameofcompany" in h or h == "companyname":
            mapping["company"] = idx
        elif h == "sector":
            mapping["sector"] = idx
        elif "noofshare" in h or "numberofshare" in h:
            mapping["share_count"] = idx
        elif h in {"rate", "price"}:
            mapping["price"] = idx
        elif "amountofshare" in h or "amountofissue" in h or h == "amount":
            mapping["amount"] = idx
        elif "issuemanager" in h or h == "manager":
            mapping["manager"] = idx
        elif "dateofapplication" in h or h == "applicationdate":
            mapping["application_date"] = idx
        elif "dateofcomment" in h or h == "commentdate":
            mapping["comment_date"] = idx
        elif "dateofreply" in h or h == "replydate":
            mapping["reply_date"] = idx
        elif "processingstatus" in h or h in {"remarks", "status"}:
            mapping["processing_status"] = idx
    return mapping


def parse_right_approved_pdf(
    pdf_path: str,
    *,
    known_symbols: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Parse SEBON Right Share Approved PDF into normalized approved items."""
    import pdfplumber

    items: list[dict[str, Any]] = []
    as_on = ""
    cont_keys = {
        "company": "company_name",
        "sector": "sector",
        "shares_before": "from_label",
        "shares_after": "to_label",
        "share_count": "public_issue_size",
        "amount": "public_issue_amount",
        "manager": "issue_manager",
        "approval_date": "approval_date",
    }

    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            text = page.extract_text() or ""
            m_date = AS_ON_RE.search(text)
            if m_date and not as_on:
                as_on = format_date(m_date.group(1))

            last_item: dict[str, Any] | None = None
            for table in _extract_tables_with_header_check(
                page, _right_approved_header_map, _RIGHT_APPROVED_VLINES, use_text_fallback=True
            ):
                mapping: dict[str, int] = {}
                for raw_row in table:
                    row = [clean(c) for c in (raw_row or [])]
                    if not any(row):
                        continue
                    detected = _right_approved_header_map(row)
                    if "sn" in detected and "company" in detected:
                        mapping = detected
                        last_item = None
                        continue
                    if not mapping:
                        continue
                    serial = row[mapping["sn"]] if mapping["sn"] < len(row) else ""
                    if re.fullmatch(r"\d+", serial):
                        def val(field: str) -> str:
                            idx = mapping.get(field, -1)
                            return row[idx] if 0 <= idx < len(row) else ""

                        comp_name = val("company")
                        qty = parse_number(val("share_count"))
                        amt = parse_number(val("amount"))
                        ratio = val("ratio")
                        entry = {
                            "sn": serial,
                            "symbol": "",
                            "company_name": comp_name,
                            "company_key": base_norm(comp_name),
                            "sector": normalize_sector(val("sector") or "Others"),
                            "from_label": parse_number(val("shares_before")) or ratio,
                            "to_label": parse_number(val("shares_after")),
                            "shares_registered": "",
                            "rate": calc_price(qty, amt, comp_name),
                            "amount_registered": "",
                            "public_issue_size": qty,
                            "public_issue_amount": amt,
                            "public_issue_percent": "",
                            "promoter_shares": "",
                            "promoter_percent": "",
                            "issue_manager": val("manager"),
                            "approval_date": format_date(val("approval_date")),
                        }
                        items.append(entry)
                        last_item = entry
                    elif _is_ignored_sebon_row(row):
                        last_item = None
                    elif last_item:
                        _append_continuation_fields(last_item, row, mapping, cont_keys)

    for item in items:
        item["company_key"] = base_norm(item["company_name"])
        item["sector"] = normalize_sector(item.get("sector") or "Others")
        item["public_issue_size"] = parse_number(item.get("public_issue_size"))
        item["public_issue_amount"] = parse_number(item.get("public_issue_amount"))
        item["approval_date"] = format_date(item.get("approval_date"))
        item["rate"] = calc_price(
            item["public_issue_size"], item["public_issue_amount"], item["company_name"]
        )

    symbols = generate_symbols_batch(
        [c["company_name"].split("(")[0].strip() for c in items],
        known_symbols=known_symbols,
    )
    for item, sym in zip(items, symbols):
        item["symbol"] = sym

    return {"as_on": as_on, "fiscal_year": "", "items": items}


def parse_right_pipeline_pdf(
    pdf_path: str,
    *,
    known_symbols: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Parse SEBON Right Share Application List PDF into stage-grouped pipeline items."""
    import pdfplumber

    as_on = ""
    current_section = _RIGHT_SECTIONS[0]
    grouped: dict[str, list[dict[str, Any]]] = {s: [] for s in _RIGHT_SECTIONS}
    cont_keys = {
        "company": "company_name",
        "sector": "sector",
        "ratio": "issue_type",
        "share_count": "share_quantity",
        "amount": "issue_amount",
        "manager": "issue_manager",
        "application_date": "application_date",
        "comment_date": "comment_date",
        "reply_date": "reply_date",
        "processing_status": "remarks",
    }

    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            text = page.extract_text() or ""
            m_date = AS_ON_RE.search(text)
            if m_date and not as_on:
                as_on = format_date(m_date.group(1))

            last_item: dict[str, Any] | None = None
            for table in _extract_tables_with_header_check(
                page, _right_pipeline_header_map, _RIGHT_PIPELINE_VLINES
            ):
                mapping: dict[str, int] = {}
                for raw_row in table:
                    row = [clean(c) for c in (raw_row or [])]
                    if not any(row):
                        continue
                    sec = _section_in_row(row, _RIGHT_SECTIONS)
                    if sec:
                        current_section = sec
                        last_item = None
                        continue
                    detected = _right_pipeline_header_map(row)
                    if "sn" in detected and "company" in detected:
                        mapping = detected
                        last_item = None
                        continue
                    if not mapping:
                        continue
                    serial = row[mapping["sn"]] if mapping["sn"] < len(row) else ""
                    if re.fullmatch(r"\d+", serial):
                        def val(field: str) -> str:
                            idx = mapping.get(field, -1)
                            return row[idx] if 0 <= idx < len(row) else ""

                        comp_name = val("company")
                        qty = parse_number(val("share_count"))
                        amt = parse_number(val("amount"))
                        last_item = {
                            "sn": serial,
                            "symbol": "",
                            "company_name": comp_name,
                            "company_key": base_norm(comp_name),
                            "sector": normalize_sector(val("sector") or "Others"),
                            "issue_type": val("ratio"),
                            "stage_number": _RIGHT_SECTIONS.index(current_section) + 1,
                            "stage_name": current_section,
                            "share_quantity": qty,
                            "issue_amount": amt,
                            "price": calc_price(qty, amt, comp_name),
                            "issue_manager": val("manager"),
                            "application_date": format_date(val("application_date")),
                            "comment_date": format_date(val("comment_date")),
                            "reply_date": format_date(val("reply_date")),
                            "remarks": val("processing_status"),
                            "circular_notes": "",
                            "net_worth_per_share": "",
                            "cod": "",
                        }
                        grouped[current_section].append(last_item)
                    elif _is_ignored_sebon_row(row):
                        last_item = None
                    elif last_item:
                        _append_continuation_fields(last_item, row, mapping, cont_keys)

    stages: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []
    for idx, sec in enumerate(_RIGHT_SECTIONS, start=1):
        sec_items = grouped[sec]
        if sec_items:
            stages.append(
                {"stage_number": idx, "stage_name": sec, "total_applications": len(sec_items)}
            )
            items.extend(sec_items)

    for item in items:
        item["company_key"] = base_norm(item["company_name"])
        item["sector"] = normalize_sector(item.get("sector") or "Others")
        item["share_quantity"] = parse_number(item.get("share_quantity"))
        item["issue_amount"] = parse_number(item.get("issue_amount"))
        item["price"] = calc_price(item["share_quantity"], item["issue_amount"], item["company_name"])

    symbols = generate_symbols_batch(
        [c["company_name"].split("(")[0].strip() for c in items],
        known_symbols=known_symbols,
    )
    for item, sym in zip(items, symbols):
        item["symbol"] = sym

    return {"as_on": as_on, "fiscal_year": "", "stages": stages, "items": items}


def parse_fpo_approved_pdf(
    pdf_path: str,
    *,
    known_symbols: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Parse SEBON FPO Approved PDF into normalized approved items."""
    import pdfplumber

    items: list[dict[str, Any]] = []
    as_on = ""
    cont_keys = {
        "company": "company_name",
        "sector": "sector",
        "shares_before": "from_label",
        "shares_after": "to_label",
        "share_count": "public_issue_size",
        "price": "rate",
        "registered_amount": "amount_registered",
        "amount": "public_issue_amount",
        "manager": "issue_manager",
        "approval_date": "approval_date",
    }

    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            text = page.extract_text() or ""
            m_date = AS_ON_RE.search(text)
            if m_date and not as_on:
                as_on = format_date(m_date.group(1))

            last_item: dict[str, Any] | None = None
            for table in _extract_tables_with_header_check(
                page, _fpo_approved_header_map, _FPO_APPROVED_VLINES, use_bands=True
            ):
                mapping: dict[str, int] = {}
                for raw_row in table:
                    row = [clean(c) for c in (raw_row or [])]
                    if not any(row):
                        continue
                    detected = _fpo_approved_header_map(row)
                    if "sn" in detected and "company" in detected:
                        mapping = detected
                        last_item = None
                        continue
                    if not mapping:
                        continue
                    serial = row[mapping["sn"]] if mapping["sn"] < len(row) else ""
                    if re.fullmatch(r"\d+", serial):
                        def val(field: str) -> str:
                            idx = mapping.get(field, -1)
                            return row[idx] if 0 <= idx < len(row) else ""

                        comp_name = val("company")
                        qty = parse_number(val("share_count"))
                        rate_val = parse_number(val("price"))
                        amt = parse_number(val("amount"))
                        entry = {
                            "sn": serial,
                            "symbol": "",
                            "company_name": comp_name,
                            "company_key": base_norm(comp_name),
                            "sector": normalize_sector(val("sector") or "Others"),
                            "from_label": parse_number(val("shares_before")),
                            "to_label": parse_number(val("shares_after")),
                            "shares_registered": "",
                            "rate": calc_price(qty, amt, comp_name, rate_val),
                            "amount_registered": parse_number(val("registered_amount")),
                            "public_issue_size": qty,
                            "public_issue_amount": amt,
                            "public_issue_percent": "",
                            "promoter_shares": "",
                            "promoter_percent": "",
                            "issue_manager": val("manager"),
                            "approval_date": format_date(val("approval_date")),
                        }
                        items.append(entry)
                        last_item = entry
                    elif _is_ignored_sebon_row(row):
                        last_item = None
                    elif last_item:
                        _append_continuation_fields(last_item, row, mapping, cont_keys)

    for item in items:
        item["company_key"] = base_norm(item["company_name"])
        item["sector"] = normalize_sector(item.get("sector") or "Others")
        item["public_issue_size"] = parse_number(item.get("public_issue_size"))
        item["public_issue_amount"] = parse_number(item.get("public_issue_amount"))
        item["amount_registered"] = parse_number(item.get("amount_registered"))
        item["approval_date"] = format_date(item.get("approval_date"))
        item["rate"] = calc_price(
            item["public_issue_size"],
            item["public_issue_amount"],
            item["company_name"],
            item.get("rate", ""),
        )

    symbols = generate_symbols_batch(
        [c["company_name"].split("(")[0].strip() for c in items],
        known_symbols=known_symbols,
    )
    for item, sym in zip(items, symbols):
        item["symbol"] = sym

    return {"as_on": as_on, "fiscal_year": "", "items": items}


def parse_fpo_pipeline_pdf(
    pdf_path: str,
    *,
    known_symbols: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Parse SEBON FPO Application List PDF into stage-grouped pipeline items."""
    import pdfplumber

    as_on = ""
    current_section = _FPO_SECTIONS[0]
    grouped: dict[str, list[dict[str, Any]]] = {s: [] for s in _FPO_SECTIONS}
    cont_keys = {
        "company": "company_name",
        "sector": "sector",
        "share_count": "share_quantity",
        "price": "price",
        "amount": "issue_amount",
        "manager": "issue_manager",
        "application_date": "application_date",
        "comment_date": "comment_date",
        "reply_date": "reply_date",
        "processing_status": "remarks",
    }

    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            text = page.extract_text() or ""
            m_date = AS_ON_RE.search(text)
            if m_date and not as_on:
                as_on = format_date(m_date.group(1))

            last_item: dict[str, Any] | None = None
            for table in _extract_tables_with_header_check(
                page, _fpo_pipeline_header_map, _FPO_PIPELINE_VLINES, use_bands=True
            ):
                mapping: dict[str, int] = {}
                for raw_row in table:
                    row = [clean(c) for c in (raw_row or [])]
                    if not any(row):
                        continue
                    sec = _section_in_row(row, _FPO_SECTIONS)
                    if sec:
                        current_section = sec
                        last_item = None
                        continue
                    detected = _fpo_pipeline_header_map(row)
                    if "sn" in detected and "company" in detected:
                        mapping = detected
                        last_item = None
                        continue
                    if not mapping:
                        continue
                    serial = row[mapping["sn"]] if mapping["sn"] < len(row) else ""
                    if re.fullmatch(r"\d+", serial):
                        has_comment_cols = "comment_date" in mapping or "reply_date" in mapping

                        def val(field: str) -> str:
                            idx = mapping.get(field, -1)
                            if idx < 0 or idx >= len(row):
                                return ""
                            if field == "processing_status" and not has_comment_cols:
                                return clean(" ".join(row[idx:]))
                            return row[idx]

                        comp_name = val("company")
                        qty = parse_number(val("share_count"))
                        rate_val = parse_number(val("price"))
                        amt = parse_number(val("amount"))
                        last_item = {
                            "sn": serial,
                            "symbol": "",
                            "company_name": comp_name,
                            "company_key": base_norm(comp_name),
                            "sector": normalize_sector(val("sector") or "Others"),
                            "issue_type": "FPO",
                            "stage_number": _FPO_SECTIONS.index(current_section) + 1,
                            "stage_name": current_section,
                            "share_quantity": qty,
                            "issue_amount": amt,
                            "price": calc_price(qty, amt, comp_name, rate_val),
                            "issue_manager": val("manager"),
                            "application_date": format_date(val("application_date")),
                            "comment_date": format_date(val("comment_date")),
                            "reply_date": format_date(val("reply_date")),
                            "remarks": val("processing_status"),
                            "circular_notes": "",
                            "net_worth_per_share": "",
                            "cod": "",
                        }
                        grouped[current_section].append(last_item)
                    elif _is_ignored_sebon_row(row):
                        last_item = None
                    elif last_item:
                        _append_continuation_fields(
                            last_item, row, mapping, cont_keys, join_trailing_remarks=True
                        )

    stages: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []
    for idx, sec in enumerate(_FPO_SECTIONS, start=1):
        sec_items = grouped[sec]
        if sec_items:
            stages.append(
                {"stage_number": idx, "stage_name": sec, "total_applications": len(sec_items)}
            )
            items.extend(sec_items)

    for item in items:
        item["company_key"] = base_norm(item["company_name"])
        item["sector"] = normalize_sector(item.get("sector") or "Others")
        item["share_quantity"] = parse_number(item.get("share_quantity"))
        item["issue_amount"] = parse_number(item.get("issue_amount"))
        item["price"] = calc_price(
            item["share_quantity"],
            item["issue_amount"],
            item["company_name"],
            item.get("price", ""),
        )

    symbols = generate_symbols_batch(
        [c["company_name"].split("(")[0].strip() for c in items],
        known_symbols=known_symbols,
    )
    for item, sym in zip(items, symbols):
        item["symbol"] = sym

    return {"as_on": as_on, "fiscal_year": "", "stages": stages, "items": items}
