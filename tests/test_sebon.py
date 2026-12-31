"""Unit tests for SEBON Pipeline helpers, parsers, diffing, skip logic, and API routes."""

from __future__ import annotations

from fastapi.testclient import TestClient

from api.index import app
from api.sebon.common import (
    PdfListing,
    calc_price,
    format_date,
    format_percent,
    generate_symbols_batch,
    normalize_sector,
)
from api.sebon.diff import diff_approved_items, diff_pipeline_items
from api.sebon.parsers import ensure_final_stage, merge_stage_and_pipeline
from api.sebon.service import _is_unchanged


def test_common_normalization_helpers() -> None:
    assert calc_price("100000", "10000000") == "100"
    assert calc_price("100000", "25000000") == "250"
    assert calc_price("", "", "Sample Co. @ 312.5") == "312.5"
    assert calc_price("1000", "100000", rate="150") == "150"
    assert format_percent("35%") == "0.35"
    assert format_date("2082/08/10") == "2082-08-10"
    assert normalize_sector("Commerical Banks") == "Commercial Banks"
    assert normalize_sector("Developement Banks") == "Development Banks"
    assert normalize_sector("Non -Life Insurance") == "Non-Life Insurance"


def test_generate_symbols_batch_prefers_known_and_falls_back_until_listed() -> None:
    known = {"nabilbanklimited": "NABIL", "maruticementslimited": "MARUTI"}
    symbols = generate_symbols_batch(
        [
            "Nabil Bank Limited",
            "Maruti Cements Ltd. ( For Local and General Public along with premium @426)",
            "Big Agro Group Limited (For General Public)",
        ],
        known_symbols=known,
    )
    assert symbols == ["NABIL", "MARUTI", "BAG"]

    # Once ShareSansar lists it later, the official symbol replaces the fallback.
    updated = generate_symbols_batch(
        ["Big Agro Group Limited (For General Public)"],
        known_symbols={**known, "bigagrogrouplimited": "BAGL"},
    )
    assert updated == ["BAGL"]


def test_ensure_final_stage_adds_stage_6_when_omitted() -> None:
    stages = [
        {"stage_number": 1, "stage_name": "Preliminary Review", "total_applications": 2},
        {"stage_number": 3, "stage_name": "Replied and Under Review", "total_applications": 5},
    ]
    result = ensure_final_stage(stages)
    assert [s["stage_number"] for s in result] == [1, 3, 6]
    assert result[-1]["stage_name"] == "Final Review"
    assert result[-1]["total_applications"] == 0


def test_merge_stage_and_pipeline_combines_and_preserves_extra_companies() -> None:
    stage_items = [
        {
            "company_key": "alphahydrolimited",
            "company_name": "Alpha Hydro Limited",
            "sector": "Hydropower",
            "stage_number": 3,
            "stage_name": "Replied and Under Review",
            "remarks": "",
        }
    ]
    pipeline_items = [
        {
            "company_key": "alphahydrolimited",
            "company_name": "Alpha Hydro Limited",
            "sector": "Hydropower",
            "remarks": "Comment sent",
        },
        {
            "company_key": "betafinancelimited",
            "company_name": "Beta Finance Limited",
            "sector": "Finance",
            "stage_number": None,
            "stage_name": "",
            "remarks": "New filing",
        },
    ]
    merged = merge_stage_and_pipeline(stage_items, pipeline_items)
    assert len(merged) == 2
    assert merged[0]["stage_number"] == 3
    assert merged[0]["remarks"] == "Comment sent"
    assert merged[1]["company_key"] == "betafinancelimited"


def test_diff_pipeline_and_approved_items() -> None:
    old_pipe = [
        {
            "company_key": "alphahydro",
            "symbol": "AHL",
            "company_name": "Alpha Hydro",
            "stage_number": 1,
            "stage_name": "Preliminary Review",
            "price": "100",
        },
        {
            "company_key": "oldco",
            "symbol": "OLD",
            "company_name": "Old Co",
            "stage_number": 2,
            "stage_name": "Under Review",
            "price": "100",
        },
    ]
    new_pipe = [
        {
            "company_key": "alphahydro",
            "symbol": "AHL",
            "company_name": "Alpha Hydro",
            "stage_number": 4,
            "stage_name": "Final Stage",
            "price": "120",
        },
        {
            "company_key": "newco",
            "symbol": "NEW",
            "company_name": "New Co",
            "stage_number": 1,
            "stage_name": "Preliminary Review",
            "price": "100",
        },
    ]
    changes = diff_pipeline_items(old_pipe, new_pipe)
    types = {c["change_type"] for c in changes}
    assert types == {"added", "removed", "stage_moved", "updated"}

    old_app = [
        {
            "company_key": "alphahydro",
            "symbol": "AHL",
            "company_name": "Alpha Hydro",
            "rate": "100",
        }
    ]
    new_app = [
        {
            "company_key": "alphahydro",
            "symbol": "AHL",
            "company_name": "Alpha Hydro",
            "rate": "150",
        }
    ]
    app_changes = diff_approved_items(old_app, new_app)
    assert len(app_changes) == 1
    assert app_changes[0]["change_type"] == "updated"


def test_is_unchanged_skips_only_when_url_and_date_match() -> None:
    listing = PdfListing(
        url="https://www.sebon.gov.np/uploads/2026/11/03/file.pdf",
        title="Stage-wise IPO",
        published_date="2083-07-17",
    )
    assert _is_unchanged(None, listing) is False
    assert (
        _is_unchanged(
            {
                "source_pdf_url": listing.url,
                "source_published_date": listing.published_date,
            },
            listing,
        )
        is True
    )
    assert (
        _is_unchanged(
            {
                "source_pdf_url": listing.url,
                "source_published_date": "2083-07-10",
            },
            listing,
        )
        is False
    )
    assert (
        _is_unchanged(
            {
                "source_pdf_url": "https://www.sebon.gov.np/uploads/2026/10/01/old.pdf",
                "source_published_date": listing.published_date,
            },
            listing,
        )
        is False
    )


def test_sebon_api_routes(monkeypatch) -> None:
    client = TestClient(app)

    assert client.get("/api/sebon/unknown/pipeline").status_code == 404
    assert client.get("/api/sebon/ipo/invalid").status_code == 404

    monkeypatch.setattr("api.index.sebon_database_configured", lambda: True)
    monkeypatch.setattr(
        "api.index.load_sebon_pipeline_view",
        lambda category: {
            "category": category,
            "feed": "pipeline",
            "as_on": "2083-07-17",
            "fiscal_year": "2083/84",
            "stages": [],
            "items": [],
            "recent_changes": [],
        },
    )
    resp = client.get("/api/sebon/ipo/pipeline")
    assert resp.status_code == 200
    assert resp.json()["category"] == "ipo"
    assert "sebon" in resp.headers.get("Vercel-Cache-Tag", "")

    assert client.post("/api/sebon/cron?category=ipo").status_code == 401

    monkeypatch.setattr("api.index.get_sebon_snapshot_meta", lambda cat, feed: None)
    monkeypatch.setattr(
        "api.index.sync_sebon_category",
        lambda category, force=False: {
            "category": category,
            "synced_any": False,
            "pipeline": {"status": "unchanged", "published_date": "2026-12-22"},
            "approved": {"status": "unchanged", "published_date": "2026-12-23"},
        },
    )
    check_resp = client.post("/api/sebon/ipo/check-updates")
    assert check_resp.status_code == 200
    assert check_resp.json()["synced_any"] is False
    assert check_resp.headers.get("Cache-Control") == "no-store"

    monkeypatch.setattr(
        "api.index.load_sebon_approved_company_detail",
        lambda category, symbol: (
            {
                "category": category,
                "symbol": symbol,
                "company_name": "Sample Hydro Limited",
                "rate": 100.0,
            }
            if symbol == "SAMPLE"
            else None
        ),
    )
    detail_resp = client.get("/api/sebon/ipo/approved/SAMPLE")
    assert detail_resp.status_code == 200
    assert detail_resp.json()["symbol"] == "SAMPLE"
    assert client.get("/api/sebon/ipo/approved/MISSING").status_code == 404

    monkeypatch.setattr(
        "api.index.load_sebon_pipeline_company_detail",
        lambda category, symbol: (
            {
                "category": category,
                "symbol": symbol,
                "company_name": "Sample Pipeline Hydro Limited",
                "stage_number": 3,
                "price": 100.0,
            }
            if symbol == "PIPECO"
            else None
        ),
    )
    pipe_detail_resp = client.get("/api/sebon/ipo/pipeline/PIPECO")
    assert pipe_detail_resp.status_code == 200
    assert pipe_detail_resp.json()["symbol"] == "PIPECO"
    assert client.get("/api/sebon/ipo/pipeline/MISSING").status_code == 404


def test_public_issue_announcement_extractors() -> None:
    from api.sebon.announcements import (
        detect_issue_type,
        extract_audience_groups,
        extract_issue_dates,
        extract_location,
        extract_unit_mentions,
        is_public_issue_notice,
    )

    msg = (
        "Sample Hydropower Limited is issuing 1,000,000 units IPO shares to "
        "Project-Affected Locals of Lamjung District and 500,000 units to "
        "Foreign Nepalese Employees from Poush 10 to 14, 2083."
    )
    assert detect_issue_type(msg) == "ipo"
    assert detect_issue_type("ABC Bank FPO opening soon") == "fpo"
    assert extract_issue_dates(msg) == ("2083-09-10", "2083-09-14")
    assert [g["category"] for g in extract_audience_groups(msg)] == ["local", "foreign"]
    assert [u[1] for u in extract_unit_mentions(msg)] == [1000000.0, 500000.0]
    assert "Lamjung" in extract_location(msg)
    assert is_public_issue_notice(msg, "ipo", "2083-09-10") is True
    assert is_public_issue_notice("Sample Co. IPO allotment notice", "ipo", None) is False
    assert is_public_issue_notice("Sample Co. has allotted its IPO shares", "ipo", "2083-09-10") is False
    assert is_public_issue_notice("Sample Co. is closing its IPO shares", "ipo", "2083-09-10") is False

    from api.sebon.announcements import consolidate_public_issues

    consolidated = consolidate_public_issues(
        [
            {
                "symbol": "TEST",
                "issue_type": "ipo",
                "issue_category": "foreign",
                "opening_date": "",
                "closing_date": "",
                "units": 60000,
                "announcement_time": "2083-08-25",
                "source_url": "u1",
            },
            {
                "symbol": "TEST",
                "issue_type": "ipo",
                "issue_category": "foreign",
                "opening_date": "2083-08-14",
                "closing_date": "2083-08-17",
                "units": 60000,
                "announcement_time": "2083-08-03",
                "source_url": "u2",
            },
        ]
    )
    assert len(consolidated) == 1
    assert consolidated[0]["opening_date"] == "2083-08-14"
    assert consolidated[0]["closing_date"] == "2083-08-17"


def test_public_issues_list_api(monkeypatch) -> None:
    client = TestClient(app)
    assert client.get("/api/public-issues?issue_type=invalid").status_code == 400

    monkeypatch.setattr("api.index.sebon_database_configured", lambda: True)
    monkeypatch.setattr(
        "api.index.load_sebon_public_issues_list",
        lambda issue_type: {
            "issue_type": issue_type,
            "categories": {
                "general": [],
                "foreign": [],
                "local": [],
            },
        },
    )
    resp = client.get("/api/public-issues?issue_type=ipo")
    assert resp.status_code == 200
    assert set(resp.json()["categories"].keys()) == {"general", "foreign", "local"}

    monkeypatch.setattr("api.index._public_issues_last_checked", {})
    monkeypatch.setattr(
        "api.index.sync_missing_public_issues",
        lambda issue_type: {
            "category": issue_type,
            "all_complete": False,
            "total_approved": 5,
            "symbols_checked": 3,
            "records_found": 0,
            "records_saved": 0,
        },
    )
    check_resp = client.post("/api/public-issues/check-updates?issue_type=ipo")
    assert check_resp.status_code == 200
    assert check_resp.headers.get("Cache-Control") == "no-store"
    assert check_resp.json()["symbols_checked"] == 3
    # Immediate repeat should hit the independent 60s cooldown
    assert client.post("/api/public-issues/check-updates?issue_type=ipo").status_code == 429
