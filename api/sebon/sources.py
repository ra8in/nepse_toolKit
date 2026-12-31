"""Registry of SEBON Pipeline categories and feeds (IPO now; FPO, Right, etc. later)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from api.sebon.parsers import (
    parse_fpo_approved_pdf,
    parse_fpo_pipeline_pdf,
    parse_ipo_approved_pdf,
    parse_ipo_pipeline_pdf,
    parse_ipo_stage_pdf,
    parse_right_approved_pdf,
    parse_right_pipeline_pdf,
)


@dataclass(frozen=True)
class FeedConfig:
    """Definition for a single SEBON PDF feed."""

    feed_type: str
    page_url: str
    row_matcher: Callable[[str, list[str]], bool]
    parser: Callable[..., dict[str, Any]]


def _match_stage_row(row_text_lower: str, _headers: list[str]) -> bool:
    return "stage" in row_text_lower


def _match_pipeline_row(row_text_lower: str, _headers: list[str]) -> bool:
    return (
        ("list of application" in row_text_lower or "list of" in row_text_lower)
        and "stage" not in row_text_lower
    )


def _match_approved_row(_row_text_lower: str, headers: list[str]) -> bool:
    return "title" in headers and "date" in headers


def _match_any_pdf_row(_row_text_lower: str, _headers: list[str]) -> bool:
    return True


SEBON_SOURCES: dict[str, dict[str, FeedConfig]] = {
    "ipo": {
        "stage": FeedConfig(
            feed_type="stage",
            page_url="https://www.sebon.gov.np/ipo-pipeline",
            row_matcher=_match_stage_row,
            parser=parse_ipo_stage_pdf,
        ),
        "pipeline": FeedConfig(
            feed_type="pipeline",
            page_url="https://www.sebon.gov.np/ipo-pipeline",
            row_matcher=_match_pipeline_row,
            parser=parse_ipo_pipeline_pdf,
        ),
        "approved": FeedConfig(
            feed_type="approved",
            page_url="https://www.sebon.gov.np/ipo-approved",
            row_matcher=_match_approved_row,
            parser=parse_ipo_approved_pdf,
        ),
    },
    "fpo": {
        "pipeline": FeedConfig(
            feed_type="pipeline",
            page_url="https://www.sebon.gov.np/fpo-pipeline",
            row_matcher=_match_any_pdf_row,
            parser=parse_fpo_pipeline_pdf,
        ),
        "approved": FeedConfig(
            feed_type="approved",
            page_url="https://www.sebon.gov.np/fpo-approved",
            row_matcher=_match_any_pdf_row,
            parser=parse_fpo_approved_pdf,
        ),
    },
    "right": {
        "pipeline": FeedConfig(
            feed_type="pipeline",
            page_url="https://www.sebon.gov.np/right-share-pipeline",
            row_matcher=_match_any_pdf_row,
            parser=parse_right_pipeline_pdf,
        ),
        "approved": FeedConfig(
            feed_type="approved",
            page_url="https://www.sebon.gov.np/right-share-approved",
            row_matcher=_match_any_pdf_row,
            parser=parse_right_approved_pdf,
        ),
    },
}


def get_source_config(category: str) -> dict[str, FeedConfig] | None:
    """Return feed definitions for a SEBON category (e.g., 'ipo')."""
    return SEBON_SOURCES.get((category or "").strip().lower())
