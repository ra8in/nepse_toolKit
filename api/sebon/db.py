"""Neon PostgreSQL persistence helpers for SEBON Pipeline."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from api.db import _bulk_placeholders, _connect, _float_or_none, _number, database_configured
from api.sebon.common import base_norm

__all__ = [
    "database_configured",
    "load_known_symbols",
    "get_snapshot_meta",
    "touch_snapshot_checked",
    "save_pipeline_snapshot",
    "save_approved_snapshot",
    "load_pipeline_view",
    "load_pipeline_company_detail",
    "load_approved_view",
    "load_approved_company_detail",
    "save_public_issues",
    "load_public_issues_for_symbol",
    "load_public_issues_list",
    "update_sebon_symbols",
]


def load_known_symbols() -> dict[str, str]:
    """Map normalized company names from existing `companies` rows to NEPSE symbols."""
    if not database_configured():
        return {}
    try:
        with _connect() as conn:
            rows = conn.execute("SELECT symbol, name FROM companies").fetchall()
    except Exception:
        return {}

    mapping: dict[str, str] = {}
    for row in rows:
        key = base_norm(row.get("name") or "")
        sym = str(row.get("symbol") or "").strip().upper()
        if key and sym:
            mapping[key] = sym
    return mapping


def get_snapshot_meta(issue_category: str, feed_type: str) -> dict[str, Any] | None:
    """Return the saved snapshot metadata for a SEBON category + feed type."""
    with _connect() as conn:
        row = conn.execute(
            """
            SELECT issue_category, feed_type, source_pdf_url, source_title,
                   source_published_date, as_on, fiscal_year, stages_json,
                   row_count, last_checked_at, fetched_at, updated_at
            FROM sebon_snapshots
            WHERE issue_category = %s AND feed_type = %s
            """,
            (issue_category, feed_type),
        ).fetchone()
    if not row:
        return None
    return dict(row)


def touch_snapshot_checked(issue_category: str, feed_type: str) -> None:
    """Record that SEBON listing page was checked even when PDF was unchanged."""
    with _connect() as conn:
        conn.execute(
            """
            UPDATE sebon_snapshots
            SET last_checked_at = now(), updated_at = now()
            WHERE issue_category = %s AND feed_type = %s
            """,
            (issue_category, feed_type),
        )


def _insert_changes(
    cur: Any,
    issue_category: str,
    feed_type: str,
    changes: list[dict[str, Any]],
) -> None:
    if not changes:
        return
    rows = [
        (
            issue_category,
            feed_type,
            ch["change_type"],
            ch.get("company_key") or "",
            ch.get("symbol") or "",
            ch.get("company_name") or "",
            ch.get("old_stage_number"),
            ch.get("new_stage_number"),
            ch.get("old_stage_name") or "",
            ch.get("new_stage_name") or "",
            json.dumps(ch.get("diff") or {}),
        )
        for ch in changes
    ]
    cur.execute(
        """
        INSERT INTO sebon_changes (
            issue_category, feed_type, change_type, company_key, symbol,
            company_name, old_stage_number, new_stage_number,
            old_stage_name, new_stage_name, diff_json
        ) VALUES """
        + _bulk_placeholders(len(rows), 11),
        [value for row in rows for value in row],
    )


def _dec(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    return _number(value)


def save_pipeline_snapshot(
    issue_category: str,
    *,
    items: list[dict[str, Any]],
    stages: list[dict[str, Any]],
    as_on: str,
    fiscal_year: str,
    source_pdf_url: str,
    source_title: str,
    source_published_date: str,
    source_feed: str,
    changes: list[dict[str, Any]],
    stage_meta_update: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Atomically replace pipeline items and record snapshot metadata and changes."""
    now = datetime.now(timezone.utc)

    # Deduplicate by company_key while preserving order
    deduped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        ckey = item.get("company_key") or base_norm(item.get("company_name", ""))
        if not ckey or ckey in seen:
            continue
        seen.add(ckey)
        copy = dict(item)
        copy["company_key"] = ckey
        deduped.append(copy)

    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM sebon_pipeline_items WHERE issue_category = %s",
                (issue_category,),
            )
            if deduped:
                rows = [
                    (
                        issue_category,
                        c["company_key"],
                        (c.get("symbol") or "")[:20],
                        c.get("company_name") or "",
                        c.get("sector") or "Others",
                        c.get("issue_type") or "",
                        int(c["stage_number"]) if c.get("stage_number") is not None else None,
                        c.get("stage_name") or "",
                        _dec(c.get("share_quantity")),
                        _dec(c.get("issue_amount")),
                        _dec(c.get("price")),
                        c.get("issue_manager") or "",
                        c.get("application_date") or "",
                        c.get("comment_date") or "",
                        c.get("reply_date") or "",
                        c.get("remarks") or "",
                        c.get("circular_notes") or "",
                        _dec(c.get("net_worth_per_share")),
                        c.get("cod") or "",
                        source_feed,
                        idx,
                    )
                    for idx, c in enumerate(deduped)
                ]
                cur.execute(
                    """
                    INSERT INTO sebon_pipeline_items (
                        issue_category, company_key, symbol, company_name, sector,
                        issue_type, stage_number, stage_name, share_quantity,
                        issue_amount, price, issue_manager, application_date,
                        comment_date, reply_date, remarks, circular_notes,
                        net_worth_per_share, cod, source_feed, raw_order
                    ) VALUES """
                    + _bulk_placeholders(len(rows), 21),
                    [value for row in rows for value in row],
                )

            cur.execute(
                """
                INSERT INTO sebon_snapshots (
                    issue_category, feed_type, source_pdf_url, source_title,
                    source_published_date, as_on, fiscal_year, stages_json,
                    row_count, last_checked_at, fetched_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s)
                ON CONFLICT (issue_category, feed_type) DO UPDATE SET
                    source_pdf_url = EXCLUDED.source_pdf_url,
                    source_title = EXCLUDED.source_title,
                    source_published_date = EXCLUDED.source_published_date,
                    as_on = EXCLUDED.as_on,
                    fiscal_year = EXCLUDED.fiscal_year,
                    stages_json = EXCLUDED.stages_json,
                    row_count = EXCLUDED.row_count,
                    last_checked_at = EXCLUDED.last_checked_at,
                    fetched_at = EXCLUDED.fetched_at,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    issue_category,
                    "pipeline",
                    source_pdf_url,
                    source_title,
                    source_published_date,
                    as_on,
                    fiscal_year,
                    json.dumps(stages),
                    len(deduped),
                    now,
                    now,
                    now,
                ),
            )

            if stage_meta_update:
                cur.execute(
                    """
                    INSERT INTO sebon_snapshots (
                        issue_category, feed_type, source_pdf_url, source_title,
                        source_published_date, as_on, fiscal_year, stages_json,
                        row_count, last_checked_at, fetched_at, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s)
                    ON CONFLICT (issue_category, feed_type) DO UPDATE SET
                        source_pdf_url = EXCLUDED.source_pdf_url,
                        source_title = EXCLUDED.source_title,
                        source_published_date = EXCLUDED.source_published_date,
                        as_on = EXCLUDED.as_on,
                        fiscal_year = EXCLUDED.fiscal_year,
                        stages_json = EXCLUDED.stages_json,
                        row_count = EXCLUDED.row_count,
                        last_checked_at = EXCLUDED.last_checked_at,
                        fetched_at = EXCLUDED.fetched_at,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (
                        issue_category,
                        "stage",
                        stage_meta_update.get("url", ""),
                        stage_meta_update.get("title", ""),
                        stage_meta_update.get("published_date", ""),
                        as_on,
                        fiscal_year,
                        json.dumps(stages),
                        len(deduped),
                        now,
                        now,
                        now,
                    ),
                )

            _insert_changes(cur, issue_category, "pipeline", changes)

    return {
        "row_count": len(deduped),
        "changes_count": len(changes),
        "fetched_at": now.isoformat(),
    }


def save_approved_snapshot(
    issue_category: str,
    *,
    items: list[dict[str, Any]],
    source_pdf_url: str,
    source_title: str,
    source_published_date: str,
    changes: list[dict[str, Any]],
) -> dict[str, Any]:
    """Atomically replace approved items and record snapshot metadata and changes."""
    now = datetime.now(timezone.utc)

    deduped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        ckey = item.get("company_key") or base_norm(item.get("company_name", ""))
        if not ckey or ckey in seen:
            continue
        seen.add(ckey)
        copy = dict(item)
        copy["company_key"] = ckey
        deduped.append(copy)

    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM sebon_approved_items WHERE issue_category = %s",
                (issue_category,),
            )
            if deduped:
                rows = [
                    (
                        issue_category,
                        c["company_key"],
                        (c.get("symbol") or "")[:20],
                        c.get("company_name") or "",
                        c.get("sector") or "Others",
                        c.get("from_label") or "",
                        c.get("to_label") or "",
                        _dec(c.get("shares_registered")),
                        _dec(c.get("rate")),
                        _dec(c.get("amount_registered")),
                        _dec(c.get("public_issue_size")),
                        _dec(c.get("public_issue_amount")),
                        _dec(c.get("public_issue_percent")),
                        _dec(c.get("promoter_shares")),
                        _dec(c.get("promoter_percent")),
                        c.get("issue_manager") or "",
                        c.get("approval_date") or "",
                        idx,
                    )
                    for idx, c in enumerate(deduped)
                ]
                cur.execute(
                    """
                    INSERT INTO sebon_approved_items (
                        issue_category, company_key, symbol, company_name, sector,
                        from_label, to_label, shares_registered, rate,
                        amount_registered, public_issue_size, public_issue_amount,
                        public_issue_percent, promoter_shares, promoter_percent,
                        issue_manager, approval_date, raw_order
                    ) VALUES """
                    + _bulk_placeholders(len(rows), 18),
                    [value for row in rows for value in row],
                )

            cur.execute(
                """
                INSERT INTO sebon_snapshots (
                    issue_category, feed_type, source_pdf_url, source_title,
                    source_published_date, as_on, fiscal_year, stages_json,
                    row_count, last_checked_at, fetched_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, '', '', NULL, %s, %s, %s, %s)
                ON CONFLICT (issue_category, feed_type) DO UPDATE SET
                    source_pdf_url = EXCLUDED.source_pdf_url,
                    source_title = EXCLUDED.source_title,
                    source_published_date = EXCLUDED.source_published_date,
                    row_count = EXCLUDED.row_count,
                    last_checked_at = EXCLUDED.last_checked_at,
                    fetched_at = EXCLUDED.fetched_at,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    issue_category,
                    "approved",
                    source_pdf_url,
                    source_title,
                    source_published_date,
                    len(deduped),
                    now,
                    now,
                    now,
                ),
            )

            _insert_changes(cur, issue_category, "approved", changes)

    return {
        "row_count": len(deduped),
        "changes_count": len(changes),
        "fetched_at": now.isoformat(),
    }


def _serialize_change(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "change_type": row["change_type"],
        "symbol": row.get("symbol") or "",
        "company_name": row.get("company_name") or "",
        "old_stage_number": row.get("old_stage_number"),
        "new_stage_number": row.get("new_stage_number"),
        "old_stage_name": row.get("old_stage_name") or "",
        "new_stage_name": row.get("new_stage_name") or "",
        "diff": row.get("diff_json") or {},
        "detected_at": row["detected_at"].isoformat() if row.get("detected_at") else None,
    }


def load_pipeline_view(issue_category: str) -> dict[str, Any]:
    """Load unified pipeline + stage data and recent changes from Neon."""
    with _connect() as conn:
        meta = conn.execute(
            """
            SELECT source_pdf_url, source_title, source_published_date,
                   as_on, fiscal_year, stages_json, row_count,
                   last_checked_at, fetched_at
            FROM sebon_snapshots
            WHERE issue_category = %s AND feed_type IN ('stage', 'pipeline')
            ORDER BY CASE feed_type WHEN 'stage' THEN 0 ELSE 1 END
            LIMIT 1
            """,
            (issue_category,),
        ).fetchone()

        rows = conn.execute(
            """
            SELECT company_key, symbol, company_name, sector, issue_type,
                   stage_number, stage_name, share_quantity, issue_amount,
                   price, issue_manager, application_date, comment_date,
                   reply_date, remarks, circular_notes, net_worth_per_share, cod
            FROM sebon_pipeline_items
            WHERE issue_category = %s
            ORDER BY COALESCE(stage_number, 99) ASC, LOWER(company_name) ASC, raw_order ASC
            """,
            (issue_category,),
        ).fetchall()

        change_rows = conn.execute(
            """
            SELECT change_type, symbol, company_name, old_stage_number,
                   new_stage_number, old_stage_name, new_stage_name,
                   diff_json, detected_at
            FROM sebon_changes
            WHERE issue_category = %s AND feed_type = 'pipeline'
            ORDER BY detected_at DESC, id DESC
            LIMIT 30
            """,
            (issue_category,),
        ).fetchall()

    items = [
        {
            "company_key": r["company_key"],
            "symbol": r.get("symbol") or "",
            "company_name": r["company_name"],
            "sector": r.get("sector") or "Others",
            "issue_type": r.get("issue_type") or "",
            "stage_number": r.get("stage_number"),
            "stage_name": r.get("stage_name") or "",
            "share_quantity": _float_or_none(r.get("share_quantity")),
            "issue_amount": _float_or_none(r.get("issue_amount")),
            "price": _float_or_none(r.get("price")),
            "issue_manager": r.get("issue_manager") or "",
            "application_date": r.get("application_date") or "",
            "comment_date": r.get("comment_date") or "",
            "reply_date": r.get("reply_date") or "",
            "remarks": r.get("remarks") or "",
            "circular_notes": r.get("circular_notes") or "",
            "net_worth_per_share": _float_or_none(r.get("net_worth_per_share")),
            "cod": r.get("cod") or "",
        }
        for r in rows
    ]

    stages = meta["stages_json"] if meta and meta.get("stages_json") else []
    return {
        "category": issue_category,
        "feed": "pipeline",
        "as_on": (meta.get("as_on") if meta else "") or "",
        "fiscal_year": (meta.get("fiscal_year") if meta else "") or "",
        "source_published_date": (meta.get("source_published_date") if meta else "") or "",
        "source_title": (meta.get("source_title") if meta else "") or "",
        "last_checked_at": (
            meta["last_checked_at"].isoformat()
            if meta and meta.get("last_checked_at")
            else None
        ),
        "last_updated": (
            meta["fetched_at"].isoformat() if meta and meta.get("fetched_at") else None
        ),
        "stages": stages,
        "items": items,
        "recent_changes": [_serialize_change(r) for r in change_rows],
    }


def load_approved_view(issue_category: str) -> dict[str, Any]:
    """Load approved items and recent changes from Neon."""
    with _connect() as conn:
        meta = conn.execute(
            """
            SELECT source_pdf_url, source_title, source_published_date,
                   row_count, last_checked_at, fetched_at
            FROM sebon_snapshots
            WHERE issue_category = %s AND feed_type = 'approved'
            """,
            (issue_category,),
        ).fetchone()

        rows = conn.execute(
            """
            SELECT company_key, symbol, company_name, sector, from_label, to_label,
                   shares_registered, rate, amount_registered, public_issue_size,
                   public_issue_amount, public_issue_percent, promoter_shares,
                   promoter_percent, issue_manager, approval_date
            FROM sebon_approved_items
            WHERE issue_category = %s
            ORDER BY CASE WHEN COALESCE(approval_date, '') = '' THEN 1 ELSE 0 END ASC,
                     approval_date DESC,
                     raw_order ASC
            """,
            (issue_category,),
        ).fetchall()

        change_rows = conn.execute(
            """
            SELECT change_type, symbol, company_name, old_stage_number,
                   new_stage_number, old_stage_name, new_stage_name,
                   diff_json, detected_at
            FROM sebon_changes
            WHERE issue_category = %s AND feed_type = 'approved'
            ORDER BY detected_at DESC, id DESC
            LIMIT 30
            """,
            (issue_category,),
        ).fetchall()

    items = [
        {
            "company_key": r["company_key"],
            "symbol": r.get("symbol") or "",
            "company_name": r["company_name"],
            "sector": r.get("sector") or "Others",
            "from_label": r.get("from_label") or "",
            "to_label": r.get("to_label") or "",
            "shares_registered": _float_or_none(r.get("shares_registered")),
            "rate": _float_or_none(r.get("rate")),
            "amount_registered": _float_or_none(r.get("amount_registered")),
            "public_issue_size": _float_or_none(r.get("public_issue_size")),
            "public_issue_amount": _float_or_none(r.get("public_issue_amount")),
            "public_issue_percent": _float_or_none(r.get("public_issue_percent")),
            "promoter_shares": _float_or_none(r.get("promoter_shares")),
            "promoter_percent": _float_or_none(r.get("promoter_percent")),
            "issue_manager": r.get("issue_manager") or "",
            "approval_date": r.get("approval_date") or "",
        }
        for r in rows
    ]

    return {
        "category": issue_category,
        "feed": "approved",
        "source_published_date": (meta.get("source_published_date") if meta else "") or "",
        "source_title": (meta.get("source_title") if meta else "") or "",
        "last_checked_at": (
            meta["last_checked_at"].isoformat()
            if meta and meta.get("last_checked_at")
            else None
        ),
        "last_updated": (
            meta["fetched_at"].isoformat() if meta and meta.get("fetched_at") else None
        ),
        "items": items,
        "recent_changes": [_serialize_change(r) for r in change_rows],
    }


def load_pipeline_company_detail(issue_category: str, symbol: str) -> dict[str, Any] | None:
    """Load full details for a single SEBON pipeline company by symbol."""
    clean_symbol = (symbol or "").strip().upper()
    if not clean_symbol:
        return None
    with _connect() as conn:
        row = conn.execute(
            """
            SELECT company_key, symbol, company_name, sector, issue_type,
                   stage_number, stage_name, share_quantity, issue_amount,
                   price, issue_manager, application_date, comment_date,
                   reply_date, remarks, circular_notes, net_worth_per_share,
                   cod, source_feed, updated_at
            FROM sebon_pipeline_items
            WHERE issue_category = %s AND UPPER(symbol) = %s
            LIMIT 1
            """,
            (issue_category, clean_symbol),
        ).fetchone()
        if not row:
            return None

        meta = conn.execute(
            """
            SELECT as_on, fiscal_year, stages_json, fetched_at
            FROM sebon_snapshots
            WHERE issue_category = %s AND feed_type IN ('stage', 'pipeline')
            ORDER BY CASE feed_type WHEN 'stage' THEN 0 ELSE 1 END
            LIMIT 1
            """,
            (issue_category,),
        ).fetchone()

        change_rows = conn.execute(
            """
            SELECT change_type, symbol, company_name, old_stage_number,
                   new_stage_number, old_stage_name, new_stage_name,
                   diff_json, detected_at
            FROM sebon_changes
            WHERE issue_category = %s AND feed_type = 'pipeline'
              AND UPPER(symbol) = %s
            ORDER BY detected_at DESC, id DESC
            LIMIT 20
            """,
            (issue_category, clean_symbol),
        ).fetchall()

    return {
        "category": issue_category,
        "company_key": row["company_key"],
        "symbol": row.get("symbol") or "",
        "company_name": row["company_name"],
        "sector": row.get("sector") or "Others",
        "issue_type": row.get("issue_type") or "",
        "stage_number": row.get("stage_number"),
        "stage_name": row.get("stage_name") or "",
        "share_quantity": _float_or_none(row.get("share_quantity")),
        "issue_amount": _float_or_none(row.get("issue_amount")),
        "price": _float_or_none(row.get("price")),
        "issue_manager": row.get("issue_manager") or "",
        "application_date": row.get("application_date") or "",
        "comment_date": row.get("comment_date") or "",
        "reply_date": row.get("reply_date") or "",
        "remarks": row.get("remarks") or "",
        "circular_notes": row.get("circular_notes") or "",
        "net_worth_per_share": _float_or_none(row.get("net_worth_per_share")),
        "cod": row.get("cod") or "",
        "as_on": (meta.get("as_on") if meta else "") or "",
        "fiscal_year": (meta.get("fiscal_year") if meta else "") or "",
        "last_updated": (
            meta["fetched_at"].isoformat() if meta and meta.get("fetched_at") else None
        ),
        "stages": (meta.get("stages_json") if meta and meta.get("stages_json") else []),
        "recent_changes": [_serialize_change(r) for r in change_rows],
    }


def load_approved_company_detail(issue_category: str, symbol: str) -> dict[str, Any] | None:
    """Load full details for a single SEBON approved company by symbol."""
    clean_symbol = (symbol or "").strip().upper()
    if not clean_symbol:
        return None
    with _connect() as conn:
        row = conn.execute(
            """
            SELECT company_key, symbol, company_name, sector, from_label, to_label,
                   shares_registered, rate, amount_registered, public_issue_size,
                   public_issue_amount, public_issue_percent, promoter_shares,
                   promoter_percent, issue_manager, approval_date, updated_at
            FROM sebon_approved_items
            WHERE issue_category = %s AND UPPER(symbol) = %s
            LIMIT 1
            """,
            (issue_category, clean_symbol),
        ).fetchone()
        if not row:
            return None
        meta = conn.execute(
            """
            SELECT source_published_date, fetched_at
            FROM sebon_snapshots
            WHERE issue_category = %s AND feed_type = 'approved'
            """,
            (issue_category,),
        ).fetchone()
        issue_rows = conn.execute(
            """
            SELECT issue_type, issue_category, opening_date, closing_date,
                   units, location, announcement_time
            FROM sebon_public_issues
            WHERE UPPER(symbol) = %s AND issue_type = %s
            ORDER BY opening_date DESC NULLS LAST, id DESC
            """,
            (clean_symbol, issue_category),
        ).fetchall()

    today_bs = _today_bs_iso()
    public_issues = [
        {
            "issue_type": r["issue_type"],
            "issue_category": r["issue_category"],
            "opening_date": r.get("opening_date") or "",
            "opening_date_ad": _bs_to_ad_iso(r.get("opening_date") or ""),
            "closing_date": r.get("closing_date") or "",
            "closing_date_ad": _bs_to_ad_iso(r.get("closing_date") or ""),
            "units": _float_or_none(r.get("units")),
            "location": r.get("location") or "",
            "announcement_time": r.get("announcement_time") or "",
            "status": _issue_status(
                r.get("opening_date") or "",
                r.get("closing_date") or "",
                today_bs,
            ),
        }
        for r in issue_rows
    ]

    return {
        "category": issue_category,
        "company_key": row["company_key"],
        "symbol": row.get("symbol") or "",
        "company_name": row["company_name"],
        "sector": row.get("sector") or "Others",
        "from_label": row.get("from_label") or "",
        "to_label": row.get("to_label") or "",
        "shares_registered": _float_or_none(row.get("shares_registered")),
        "rate": _float_or_none(row.get("rate")),
        "amount_registered": _float_or_none(row.get("amount_registered")),
        "public_issue_size": _float_or_none(row.get("public_issue_size")),
        "public_issue_amount": _float_or_none(row.get("public_issue_amount")),
        "public_issue_percent": _float_or_none(row.get("public_issue_percent")),
        "promoter_shares": _float_or_none(row.get("promoter_shares")),
        "promoter_percent": _float_or_none(row.get("promoter_percent")),
        "issue_manager": row.get("issue_manager") or "",
        "approval_date": row.get("approval_date") or "",
        "source_published_date": (meta.get("source_published_date") if meta else "") or "",
        "last_updated": (
            meta["fetched_at"].isoformat() if meta and meta.get("fetched_at") else None
        ),
        "public_issues": public_issues,
    }


def save_public_issues(records: list[dict[str, Any]]) -> int:
    """Upsert one clean final row per (symbol, issue_type, issue_category)."""
    if not records:
        return 0
    from api.sebon.announcements import consolidate_public_issues

    consolidated = consolidate_public_issues(records)
    if not consolidated:
        return 0

    rows = [
        (
            str(rec.get("symbol") or "").strip().upper()[:20],
            rec.get("company_name") or str(rec.get("symbol") or "").strip().upper(),
            str(rec.get("issue_type") or "other").strip().lower(),
            str(rec.get("issue_category") or "other").strip().lower(),
            rec.get("opening_date") or "",
            rec.get("closing_date") or "",
            _dec(rec.get("units")),
            rec.get("location") or "",
            (rec.get("announcement_time") or "")[:40],
            str(rec.get("source_url") or "").strip(),
            rec.get("message") or "",
        )
        for rec in consolidated
        if rec.get("symbol") and rec.get("source_url")
    ]
    if not rows:
        return 0
    changed_count = 0
    with _connect() as conn:
        with conn.cursor() as cur:
            existing_rows = cur.execute(
                """
                SELECT UPPER(symbol) AS symbol, issue_type, issue_category,
                       opening_date, closing_date, units, location
                FROM sebon_public_issues
                WHERE UPPER(symbol) = ANY(%s)
                """,
                (list({r[0] for r in rows}),),
            ).fetchall()
            existing_map = {
                (er["symbol"], er["issue_type"], er["issue_category"]): er
                for er in existing_rows
            }
            for row in rows:
                sym, _name, itype, icat, open_d, close_d, units, loc = row[:8]
                prev = existing_map.get((sym, itype, icat))
                if prev is None:
                    changed_count += 1
                    continue
                eff_open = open_d or (prev.get("opening_date") or "")
                eff_close = close_d or (prev.get("closing_date") or "")
                eff_loc = loc or (prev.get("location") or "")
                eff_units = units if units is not None else prev.get("units")
                prev_units = prev.get("units")
                if (
                    eff_open != (prev.get("opening_date") or "")
                    or eff_close != (prev.get("closing_date") or "")
                    or eff_loc != (prev.get("location") or "")
                    or (eff_units != prev_units)
                ):
                    changed_count += 1

            cur.execute(
                """
                INSERT INTO sebon_public_issues (
                    symbol, company_name, issue_type, issue_category,
                    opening_date, closing_date, units, location,
                    announcement_time, source_url, message
                ) VALUES """
                + _bulk_placeholders(len(rows), 11)
                + """
                ON CONFLICT (symbol, issue_type, issue_category) DO UPDATE SET
                    company_name = EXCLUDED.company_name,
                    opening_date = CASE WHEN EXCLUDED.opening_date <> '' THEN EXCLUDED.opening_date ELSE sebon_public_issues.opening_date END,
                    closing_date = CASE WHEN EXCLUDED.closing_date <> '' THEN EXCLUDED.closing_date ELSE sebon_public_issues.closing_date END,
                    units = COALESCE(EXCLUDED.units, sebon_public_issues.units),
                    location = CASE WHEN EXCLUDED.location <> '' THEN EXCLUDED.location ELSE sebon_public_issues.location END,
                    announcement_time = CASE WHEN EXCLUDED.announcement_time <> '' THEN EXCLUDED.announcement_time ELSE sebon_public_issues.announcement_time END,
                    source_url = EXCLUDED.source_url,
                    message = EXCLUDED.message,
                    updated_at = now()
                """,
                [value for row in rows for value in row],
            )
    return changed_count


def load_public_issues_for_symbol(symbol: str, issue_type: str = "ipo") -> list[dict[str, Any]]:
    """Return saved public issue schedules for a symbol and issue type (DB-only fields omitted)."""
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT symbol, company_name, issue_type, issue_category,
                   opening_date, closing_date, units, location,
                   announcement_time
            FROM sebon_public_issues
            WHERE UPPER(symbol) = %s AND issue_type = %s
            ORDER BY opening_date DESC NULLS LAST, id DESC
            """,
            ((symbol or "").strip().upper(), (issue_type or "ipo").strip().lower()),
        ).fetchall()
    return [
        {
            "symbol": r["symbol"],
            "company_name": r["company_name"],
            "issue_type": r["issue_type"],
            "issue_category": r["issue_category"],
            "opening_date": r.get("opening_date") or "",
            "closing_date": r.get("closing_date") or "",
            "units": _float_or_none(r.get("units")),
            "location": r.get("location") or "",
            "announcement_time": r.get("announcement_time") or "",
        }
        for r in rows
    ]


def _bs_to_ad_iso(bs_date_str: str) -> str:
    """Convert BS YYYY-MM-DD to AD YYYY-MM-DD, returning '' on empty/invalid input."""
    text = (bs_date_str or "").strip().replace("/", "-")
    if not text:
        return ""
    try:
        from nepalify import bs_to_ad

        parts = text.split("-")
        if len(parts) != 3:
            return ""
        y, m, d = int(parts[0]), int(parts[1]), int(parts[2])
        ad_y, ad_m, ad_d = bs_to_ad(y, m, d)
        return f"{ad_y:04d}-{ad_m:02d}-{ad_d:02d}"
    except Exception:
        return ""


def _today_bs_iso() -> str:
    """Return today's date in Bikram Sambat YYYY-MM-DD (Asia/Kathmandu)."""
    from zoneinfo import ZoneInfo
    from nepalify import BSDate, ad_to_bs

    today_ad = datetime.now(ZoneInfo("Asia/Kathmandu")).date()
    y, m, d = ad_to_bs(today_ad.year, today_ad.month, today_ad.day)
    return BSDate(y, m, d).strftime("%Y-%m-%d")


def _issue_status(opening_date: str, closing_date: str, today_bs: str) -> str:
    """Classify public issue schedule as not_announced, upcoming, open, or closed."""
    if not opening_date:
        return "not_announced"
    if closing_date and today_bs > closing_date:
        return "closed"
    if opening_date and today_bs < opening_date:
        return "upcoming"
    return "open"


def load_public_issues_list(issue_type: str = "ipo") -> dict[str, Any]:
    """Return approved companies paired with their public issue schedule (DB-only fields omitted)."""
    clean_type = (issue_type or "ipo").strip().lower()
    today_bs = _today_bs_iso()
    with _connect() as conn:
        approved_rows = conn.execute(
            """
            SELECT company_key, symbol, company_name, sector, rate,
                   public_issue_size, public_issue_percent, issue_manager,
                   approval_date
            FROM sebon_approved_items
            WHERE issue_category = %s
            ORDER BY CASE WHEN COALESCE(approval_date, '') = '' THEN 1 ELSE 0 END ASC,
                     approval_date DESC,
                     raw_order ASC
            """,
            (clean_type,),
        ).fetchall()
        issue_rows = conn.execute(
            """
            SELECT UPPER(symbol) AS symbol, issue_category,
                   opening_date, closing_date, units, location, announcement_time
            FROM sebon_public_issues
            WHERE issue_type = %s
            """,
            (clean_type,),
        ).fetchall()

    def _date_int(value: str) -> int:
        cleaned = (value or "").replace("-", "")
        return int(cleaned) if cleaned.isdigit() else 0

    status_rank = {"open": 0, "upcoming": 1, "not_announced": 2, "closed": 3}

    if clean_type != "ipo":
        by_sym: dict[str, dict[str, Any]] = {}
        for ir in issue_rows:
            prev = by_sym.get(ir["symbol"])
            if prev is None or (ir.get("opening_date") or "") > (prev.get("opening_date") or ""):
                by_sym[ir["symbol"]] = ir

        default_cat = "shareholders" if clean_type == "right" else "general"
        items: list[dict[str, Any]] = []
        for ar in approved_rows:
            sym = str(ar.get("symbol") or "").strip().upper()
            match = by_sym.get(sym)
            open_dt = (match.get("opening_date") if match else "") or ""
            close_dt = (match.get("closing_date") if match else "") or ""
            status = _issue_status(open_dt, close_dt, today_bs)
            units = _float_or_none(match.get("units")) if match and match.get("units") is not None else _float_or_none(ar.get("public_issue_size"))
            items.append(
                {
                    "company_key": ar["company_key"],
                    "symbol": sym,
                    "company_name": ar["company_name"],
                    "sector": ar.get("sector") or "Others",
                    "rate": _float_or_none(ar.get("rate")),
                    "issue_manager": ar.get("issue_manager") or "",
                    "approval_date": ar.get("approval_date") or "",
                    "issue_type": clean_type,
                    "issue_category": (match.get("issue_category") if match else default_cat) or default_cat,
                    "opening_date": open_dt,
                    "opening_date_ad": _bs_to_ad_iso(open_dt),
                    "closing_date": close_dt,
                    "closing_date_ad": _bs_to_ad_iso(close_dt),
                    "units": units,
                    "location": "",
                    "announced": bool(open_dt),
                    "status": status,
                }
            )
        items.sort(
            key=lambda item: (
                status_rank.get(item["status"], 4),
                _date_int(item["opening_date"])
                if item["status"] in {"open", "upcoming"}
                else -_date_int(item["opening_date"]),
                item["company_name"].lower(),
            )
        )
        return {
            "issue_type": clean_type,
            "today_bs": today_bs,
            "categories": {},
            "items": items,
        }

    categories = ("general", "foreign", "local")
    by_sym_cat: dict[tuple[str, str], dict[str, Any]] = {}
    for ir in issue_rows:
        by_sym_cat[(ir["symbol"], ir["issue_category"])] = ir

    grouped: dict[str, list[dict[str, Any]]] = {cat: [] for cat in categories}
    for ar in approved_rows:
        sym = str(ar.get("symbol") or "").strip().upper()
        for cat in categories:
            match = by_sym_cat.get((sym, cat))
            open_dt = (match.get("opening_date") if match else "") or ""
            close_dt = (match.get("closing_date") if match else "") or ""
            status = _issue_status(open_dt, close_dt, today_bs)
            grouped[cat].append(
                {
                    "company_key": ar["company_key"],
                    "symbol": sym,
                    "company_name": ar["company_name"],
                    "sector": ar.get("sector") or "Others",
                    "rate": _float_or_none(ar.get("rate")),
                    "issue_manager": ar.get("issue_manager") or "",
                    "approval_date": ar.get("approval_date") or "",
                    "issue_type": clean_type,
                    "issue_category": cat,
                    "opening_date": open_dt,
                    "opening_date_ad": _bs_to_ad_iso(open_dt),
                    "closing_date": close_dt,
                    "closing_date_ad": _bs_to_ad_iso(close_dt),
                    "units": _float_or_none(match.get("units")) if match else None,
                    "location": (match.get("location") if match else "") or "",
                    "announced": bool(open_dt),
                    "status": status,
                }
            )

    for cat in categories:
        grouped[cat].sort(
            key=lambda item: (
                status_rank.get(item["status"], 4),
                _date_int(item["opening_date"])
                if item["status"] in {"open", "upcoming"}
                else -_date_int(item["opening_date"]),
                item["company_name"].lower(),
            )
        )

    return {
        "issue_type": clean_type,
        "today_bs": today_bs,
        "categories": grouped,
    }


def update_sebon_symbols(
    issue_category: str,
    pipeline_updates: list[tuple[str, str]],
    approved_updates: list[tuple[str, str]],
) -> dict[str, int]:
    """Update stored symbols in pipeline and approved tables using matched ShareSansar symbols."""
    pipe_matched = 0
    app_matched = 0
    with _connect() as conn:
        with conn.cursor() as cur:
            for ckey, symbol in pipeline_updates:
                cur.execute(
                    """
                    UPDATE sebon_pipeline_items
                    SET symbol = %s, updated_at = now()
                    WHERE issue_category = %s AND company_key = %s
                    """,
                    (symbol[:20], issue_category, ckey),
                )
                if symbol:
                    pipe_matched += 1
            for ckey, symbol in approved_updates:
                cur.execute(
                    """
                    UPDATE sebon_approved_items
                    SET symbol = %s, updated_at = now()
                    WHERE issue_category = %s AND company_key = %s
                    """,
                    (symbol[:20], issue_category, ckey),
                )
                if symbol:
                    app_matched += 1
    return {
        "pipeline_total": len(pipeline_updates),
        "pipeline_matched": pipe_matched,
        "approved_total": len(approved_updates),
        "approved_matched": app_matched,
    }
