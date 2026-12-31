"""SEBON Pipeline sync service with last-date/file-change skip logic."""

from __future__ import annotations

import logging
import os
import tempfile
from typing import Any

from api.sebon.common import (
    PdfListing,
    download_pdf,
    fetch_sharesansar_company_lookup,
    resolve_symbol_from_lookup,
    scrape_latest_pdf_listing,
)
from api.sebon.db import (
    database_configured,
    get_snapshot_meta,
    load_approved_view,
    load_known_symbols,
    load_pipeline_view,
    save_approved_snapshot,
    save_pipeline_snapshot,
    save_public_issues,
    touch_snapshot_checked,
    update_sebon_symbols,
)
from api.sebon.diff import diff_approved_items, diff_pipeline_items
from api.sebon.parsers import ensure_final_stage, merge_stage_and_pipeline
from api.sebon.sources import get_source_config

logger = logging.getLogger("nepse.sebon.service")


def _is_unchanged(meta: dict[str, Any] | None, listing: PdfListing) -> bool:
    """
    Return True when the discovered SEBON PDF matches the last saved date & URL.

    If either the published date or the PDF URL changed (or no snapshot exists),
    returns False so we download and extract the new file.
    """
    if not meta:
        return False
    saved_url = (meta.get("source_pdf_url") or "").strip()
    saved_date = (meta.get("source_published_date") or "").strip()
    if not saved_url:
        return False
    if listing.url != saved_url:
        return False
    if listing.published_date and saved_date and listing.published_date != saved_date:
        return False
    return True


def _download_and_parse(
    url: str,
    parser: Any,
    known_symbols: dict[str, str],
) -> dict[str, Any] | None:
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
            tmp_path = tmp.name
        if not download_pdf(url, tmp_path):
            return None
        return parser(tmp_path, known_symbols=known_symbols)
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _load_authoritative_symbols() -> dict[str, str]:
    """Load DB symbols and overlay authoritative ShareSansar symbols on top."""
    combined = dict(load_known_symbols())
    sharesansar = fetch_sharesansar_company_lookup()
    if sharesansar:
        combined.update(sharesansar)
    return combined


def refresh_sebon_symbols(category: str = "ipo") -> dict[str, int]:
    """Backfill/update symbols in Neon SEBON tables using ShareSansar name matching."""
    if not database_configured():
        raise RuntimeError("DATABASE_URL is not configured.")
    known_symbols = _load_authoritative_symbols()

    pipe_view = load_pipeline_view(category)
    pipe_updates = [
        (item["company_key"], resolve_symbol_from_lookup(item["company_name"], known_symbols))
        for item in pipe_view.get("items", [])
    ]

    app_view = load_approved_view(category)
    app_updates = [
        (item["company_key"], resolve_symbol_from_lookup(item["company_name"], known_symbols))
        for item in app_view.get("items", [])
    ]

    return update_sebon_symbols(category, pipe_updates, app_updates)


def sync_public_issues(
    category: str = "ipo",
    *,
    symbols: list[str] | None = None,
    pages: int = 2,
) -> dict[str, Any]:
    """Fetch ShareSansar public issue opening dates for approved symbols and save to Neon."""
    if not database_configured():
        raise RuntimeError("DATABASE_URL is not configured.")
    from api.sebon.announcements import PublicIssueExtractor

    if symbols is None:
        view = load_approved_view(category)
        targets = sorted(
            {
                str(item.get("symbol") or "").strip().upper()
                for item in view.get("items", [])
                if item.get("symbol")
            }
        )
    else:
        targets = sorted({s.strip().upper() for s in symbols if s and s.strip()})

    extractor = PublicIssueExtractor()
    all_records: list[dict[str, Any]] = []
    for sym in targets:
        recs = extractor.fetch_for_company(sym, pages=pages)
        all_records.extend(recs)

    saved = save_public_issues(all_records)
    return {
        "category": category,
        "symbols_checked": len(targets),
        "records_found": len(all_records),
        "records_saved": saved,
    }


def sync_missing_public_issues(
    category: str = "ipo",
    *,
    pages: int = 2,
) -> dict[str, Any]:
    """
    Check ShareSansar ONLY for approved symbols missing any of general/foreign/local dates.

    Skips symbols that already have opening dates for all three categories.
    """
    if not database_configured():
        raise RuntimeError("DATABASE_URL is not configured.")
    from api.sebon.db import load_public_issues_list

    listing = load_public_issues_list(category)
    categories = listing.get("categories") or {}

    # Find approved symbols that have at least one unannounced category
    missing_symbols_set: set[str] = set()
    all_symbols_set: set[str] = set()
    if category == "ipo":
        for cat in ("general", "foreign", "local"):
            for item in categories.get(cat, []):
                sym = str(item.get("symbol") or "").strip().upper()
                if not sym:
                    continue
                all_symbols_set.add(sym)
                if not item.get("opening_date"):
                    missing_symbols_set.add(sym)
    else:
        for item in listing.get("items", []):
            sym = str(item.get("symbol") or "").strip().upper()
            if not sym:
                continue
            all_symbols_set.add(sym)
            if not item.get("opening_date"):
                missing_symbols_set.add(sym)

    targets = sorted(missing_symbols_set)
    if not targets:
        return {
            "category": category,
            "all_complete": True,
            "total_approved": len(all_symbols_set),
            "symbols_checked": 0,
            "records_found": 0,
            "records_saved": 0,
        }

    result = sync_public_issues(category, symbols=targets, pages=pages)
    return {
        "category": category,
        "all_complete": False,
        "total_approved": len(all_symbols_set),
        **result,
    }


def sync_sebon_category(category: str = "ipo", *, force: bool = False) -> dict[str, Any]:
    """
    Check SEBON listing dates for a category and only download/extract PDFs when changed.

    For `ipo`, combines the Stage-wise PDF (primary) and the Applications List PDF
    into the unified `pipeline` view, and stores `approved` separately.
    """
    if not database_configured():
        raise RuntimeError("DATABASE_URL is not configured.")

    feeds = get_source_config(category)
    if not feeds:
        raise ValueError(f"Unsupported SEBON category: {category}")

    known_symbols = _load_authoritative_symbols()
    result: dict[str, Any] = {
        "category": category,
        "synced_any": False,
        "pipeline": {"status": "skipped", "reason": "not_configured"},
        "approved": {"status": "skipped", "reason": "not_configured"},
    }

    # ── 1. Unified Pipeline (stage + pipeline) ───────────────────────────────
    stage_cfg = feeds.get("stage")
    pipe_cfg = feeds.get("pipeline")
    if stage_cfg or pipe_cfg:
        stage_listing = (
            scrape_latest_pdf_listing(stage_cfg.page_url, row_matcher=stage_cfg.row_matcher)
            if stage_cfg
            else None
        )
        pipe_listing = (
            scrape_latest_pdf_listing(pipe_cfg.page_url, row_matcher=pipe_cfg.row_matcher)
            if pipe_cfg
            else None
        )

        saved_stage = get_snapshot_meta(category, "stage") if stage_cfg else None
        saved_pipe = get_snapshot_meta(category, "pipeline") if pipe_cfg else None

        stage_unchanged = stage_listing is None or _is_unchanged(saved_stage, stage_listing)
        pipe_unchanged = pipe_listing is None or _is_unchanged(saved_pipe, pipe_listing)

        if not stage_listing and not pipe_listing:
            result["pipeline"] = {"status": "failed", "reason": "no_pdf_found"}
        elif not force and stage_unchanged and pipe_unchanged:
            if saved_stage:
                touch_snapshot_checked(category, "stage")
            if saved_pipe:
                touch_snapshot_checked(category, "pipeline")
            result["pipeline"] = {
                "status": "unchanged",
                "published_date": (
                    (stage_listing.published_date if stage_listing else "")
                    or (pipe_listing.published_date if pipe_listing else "")
                ),
            }
        else:
            stage_parsed = (
                _download_and_parse(stage_listing.url, stage_cfg.parser, known_symbols)
                if stage_cfg and stage_listing
                else None
            )
            pipe_parsed = (
                _download_and_parse(pipe_listing.url, pipe_cfg.parser, known_symbols)
                if pipe_cfg and pipe_listing
                else None
            )

            stage_items = (stage_parsed or {}).get("items", [])
            pipe_items = (pipe_parsed or {}).get("items", [])

            if not stage_items and not pipe_items:
                result["pipeline"] = {"status": "failed", "reason": "parse_empty"}
            else:
                if stage_items and pipe_items:
                    merged_items = merge_stage_and_pipeline(stage_items, pipe_items)
                    source_feed = "stage+pipeline"
                elif stage_items:
                    merged_items = stage_items
                    source_feed = "stage"
                else:
                    merged_items = pipe_items
                    source_feed = "pipeline"

                raw_stages = (
                    (stage_parsed or {}).get("stages")
                    or (pipe_parsed or {}).get("stages")
                    or []
                )
                stages = ensure_final_stage(raw_stages) if category == "ipo" else raw_stages
                as_on = (stage_parsed or {}).get("as_on") or (pipe_parsed or {}).get("as_on") or ""
                fiscal_year = (
                    (stage_parsed or {}).get("fiscal_year")
                    or (pipe_parsed or {}).get("fiscal_year")
                    or ""
                )

                old_view = load_pipeline_view(category)
                changes = diff_pipeline_items(old_view.get("items", []), merged_items)

                primary_listing = pipe_listing or stage_listing
                stage_meta_update = (
                    {
                        "url": stage_listing.url,
                        "title": stage_listing.title,
                        "published_date": stage_listing.published_date,
                    }
                    if stage_listing and stage_items
                    else None
                )

                saved = save_pipeline_snapshot(
                    category,
                    items=merged_items,
                    stages=stages,
                    as_on=as_on,
                    fiscal_year=fiscal_year,
                    source_pdf_url=primary_listing.url if primary_listing else "",
                    source_title=primary_listing.title if primary_listing else "",
                    source_published_date=(
                        primary_listing.published_date if primary_listing else ""
                    ),
                    source_feed=source_feed,
                    changes=changes,
                    stage_meta_update=stage_meta_update,
                )
                result["synced_any"] = True
                result["pipeline"] = {
                    "status": "updated",
                    "source_feed": source_feed,
                    "as_on": as_on,
                    "published_date": (
                        (stage_listing.published_date if stage_listing else "")
                        or (pipe_listing.published_date if pipe_listing else "")
                    ),
                    **saved,
                }

    # ── 2. Approved ──────────────────────────────────────────────────────────
    app_cfg = feeds.get("approved")
    if app_cfg:
        app_listing = scrape_latest_pdf_listing(
            app_cfg.page_url, row_matcher=app_cfg.row_matcher
        )
        saved_app = get_snapshot_meta(category, "approved")

        if not app_listing:
            result["approved"] = {"status": "failed", "reason": "no_pdf_found"}
        elif not force and _is_unchanged(saved_app, app_listing):
            touch_snapshot_checked(category, "approved")
            result["approved"] = {
                "status": "unchanged",
                "published_date": app_listing.published_date,
            }
        else:
            parsed = _download_and_parse(app_listing.url, app_cfg.parser, known_symbols)
            app_items = (parsed or {}).get("items", [])
            if not app_items:
                result["approved"] = {"status": "failed", "reason": "parse_empty"}
            else:
                old_view = load_approved_view(category)
                changes = diff_approved_items(old_view.get("items", []), app_items)
                saved = save_approved_snapshot(
                    category,
                    items=app_items,
                    source_pdf_url=app_listing.url,
                    source_title=app_listing.title,
                    source_published_date=app_listing.published_date,
                    changes=changes,
                )
                result["synced_any"] = True
                result["approved"] = {
                    "status": "updated",
                    "published_date": app_listing.published_date,
                    **saved,
                }

    return result
