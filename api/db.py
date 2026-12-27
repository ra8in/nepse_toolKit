"""Neon PostgreSQL schema management and dividend snapshot persistence."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

API_DIR = Path(__file__).resolve().parent
SCHEMA_PATH = API_DIR / "schema.sql"
SCHEMA_VERSION = 3
logger = logging.getLogger("nepse.db")
STATUS_LABELS = {
    "proposed": "Proposed",
    "agm_notice": "AGM Notice",
    "approved": "Approved",
}


def _clean_database_url(raw: str) -> str:
    """Trim whitespace, accidental outer quotes, or a copied `psql ` command prefix."""
    value = raw.strip()
    if value.lower().startswith("psql "):
        value = value[5:].strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1].strip()
    return value


def database_configured() -> bool:
    """Whether Neon persistence is enabled for this process."""
    return bool(
        _clean_database_url(os.environ.get("DATABASE_URL", ""))
        or _clean_database_url(os.environ.get("POSTGRES_URL", ""))
    )


def _resolve_database_url(prefer_direct: bool = False) -> str:
    """Return the configured Postgres URL (preferring direct URL for migrations)."""
    candidates = (
        ("DATABASE_URL_UNPOOLED", "POSTGRES_URL_NON_POOLING", "DATABASE_URL", "POSTGRES_URL")
        if prefer_direct
        else ("DATABASE_URL", "POSTGRES_URL")
    )
    for key in candidates:
        value = _clean_database_url(os.environ.get(key, ""))
        if value:
            return value
    return ""


def _connect(*, prefer_direct: bool = False):
    """Open a short lived connection using the configured Neon Postgres URL."""
    database_url = _resolve_database_url(prefer_direct=prefer_direct)
    if not database_url:
        raise RuntimeError("DATABASE_URL is not configured.")

    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise RuntimeError(
            "PostgreSQL support is not installed. Install the project requirements first."
        ) from exc

    return psycopg.connect(
        database_url,
        connect_timeout=10,
        row_factory=dict_row,
    )


def create_nepse_client(*, timeout: tuple[float, float] | float = (5.0, 10.0), **kwargs: Any):
    """Create a nepse_data_api.Nepse client with an enforced HTTP request timeout."""
    from nepse_data_api import Nepse

    class _TimeoutNepse(Nepse):
        def authenticate(self_inner) -> None:
            if not getattr(self_inner, "_timeout_wrapped", False) and getattr(
                self_inner, "session", None
            ) is not None:
                orig_request = self_inner.session.request
                self_inner.session.request = (
                    lambda method, url, **req_kwargs: orig_request(
                        method,
                        url,
                        timeout=req_kwargs.pop("timeout", timeout),
                        **req_kwargs,
                    )
                )
                self_inner._timeout_wrapped = True
            super().authenticate()

    return _TimeoutNepse(**kwargs)


def _parse_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif value:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _parse_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _number(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except Exception:
        return None


def _positive_decimal(value: Any) -> Decimal | None:
    dec = _number(value)
    if dec is None or not dec.is_finite() or dec <= 0:
        return None
    return dec


def resolve_face_value(
    face_value: Any = None,
    paid_up_capital: Any = None,
    listed_shares: Any = None,
) -> Decimal | None:
    """Return company face value, preferring explicit faceValue then paidUpCapital/listedShares."""
    direct = _positive_decimal(face_value)
    if direct is not None:
        rounded = direct.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if rounded > 0:
            return rounded

    shares = _positive_decimal(listed_shares)
    capital = _positive_decimal(paid_up_capital)
    if shares is not None and capital is not None:
        computed = (capital / shares).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if computed > 0:
            return computed

    return None


def _float_or_none(value: Any) -> float | None:
    if value is None:
        return None
    return float(value) if isinstance(value, Decimal) else float(value)


def _bulk_placeholders(row_count: int, column_count: int) -> str:
    row = "(" + ", ".join(["%s"] * column_count) + ")"
    return ", ".join([row] * row_count)


def migrate_database() -> None:
    """Apply the idempotent core schema and record its version."""
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    with _connect(prefer_direct=True) as conn:
        for statement in schema.split(";"):
            if statement.strip():
                conn.execute(statement)
        conn.execute(
            "INSERT INTO schema_migrations (version) VALUES (%s) ON CONFLICT (version) DO NOTHING",
            (SCHEMA_VERSION,),
        )


def _action_rows(item: dict[str, Any]) -> list[tuple[str, Decimal | None, Decimal | None, Decimal | None]]:
    bonus = _number(item.get("bonus_percent"))
    cash = _number(item.get("cash_percent"))
    right = _number(item.get("right_percent"))
    rows: list[tuple[str, Decimal | None, Decimal | None, Decimal | None]] = []

    has_dividend = any(value is not None and value != 0 for value in (bonus, cash))
    if has_dividend or not right:
        rows.append(("dividend", bonus, cash, None))
    if right is not None and right != 0:
        rows.append(("right", None, None, right))
    return rows


def _preserve_rank_column(column: str, *, allow_ca_overwrite: bool = False) -> str:
    """Build an ON CONFLICT update expression that never lets lower-status rows downgrade data."""
    curr_rank = (
        "CASE corporate_actions.status WHEN 'approved' THEN 3 WHEN 'agm_notice' THEN 2 ELSE 1 END"
    )
    new_rank = (
        "CASE EXCLUDED.status WHEN 'approved' THEN 3 WHEN 'agm_notice' THEN 2 ELSE 1 END"
    )
    if allow_ca_overwrite:
        return (
            f"CASE WHEN ({curr_rank}) <= ({new_rank}) THEN EXCLUDED.{column} "
            f"ELSE corporate_actions.{column} END"
        )
    return (
        f"CASE "
        f"WHEN ({curr_rank}) > ({new_rank}) "
        f"THEN COALESCE(corporate_actions.{column}, EXCLUDED.{column}) "
        f"WHEN EXCLUDED.source_kind = 'corporate_action' "
        f"AND COALESCE(corporate_actions.{column}, 0) <> 0 "
        f"THEN corporate_actions.{column} "
        f"ELSE COALESCE(EXCLUDED.{column}, corporate_actions.{column}) "
        f"END"
    )


def save_dividend_snapshot(
    snapshot: dict[str, Any], *, update_cursor: bool = True
) -> dict[str, Any]:
    """Upsert normalized companies, fiscal years, prices, and actions atomically."""
    items = snapshot.get("items", [])
    if not isinstance(items, list):
        raise ValueError("Snapshot items must be a list.")

    last_updated = _parse_datetime(snapshot.get("last_updated")) or datetime.now(timezone.utc)
    batch_cursor = int(snapshot.get("batch_cursor", 0))
    total_companies = int(snapshot.get("total_companies", 0))
    company_names: dict[str, str] = {}
    company_profiles: dict[str, dict[str, Any]] = {}
    fiscal_years: dict[str, int] = {}
    prices: dict[str, Decimal] = {}
    prepared_actions_by_key: dict[tuple[str, str], tuple[Any, ...]] = {}
    action_sequences: dict[tuple[str, str, str], int] = {}
    fy_dedup_by_amount: dict[
        tuple[str, str, str, Decimal | None, Decimal | None, Decimal | None], str
    ] = {}
    fy_cleanup_keys: set[
        tuple[str, str, Decimal | None, Decimal | None, Decimal | None, date | None, date | None, str]
    ] = set()
    status_rank = {"proposed": 1, "agm_notice": 2, "approved": 3}

    for item in items:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol") or "").strip().upper()
        if not symbol:
            continue
        company_name = str(item.get("company_name") or symbol).strip()
        if symbol not in company_names or (company_names[symbol] == symbol and company_name != symbol):
            company_names[symbol] = company_name

        fy_raw = str(item.get("fiscal_year") or "").strip()
        fy_bs = _normalize_fiscal_year(fy_raw) if fy_raw else None
        if fy_bs:
            fiscal_years[fy_bs] = int(fy_bs[:4])

        ltp = _number(item.get("ltp"))
        if ltp is not None:
            prices.setdefault(symbol, ltp)

        announcement_date = _parse_date(item.get("announcement_date"))
        book_close_date = _parse_date(item.get("book_close_date"))
        last_trading_day = _parse_date(item.get("last_trading_day"))
        status = str(item.get("status") or "proposed").lower()
        if status not in STATUS_LABELS:
            status = "proposed"
        source_kind = str(item.get("source_kind") or "unknown")[:24]
        headline = str(item.get("headline") or "") or None

        for action_type, bonus, cash, right_percent in _action_rows(item):
            if fy_bs:
                amount_sig = (symbol, fy_bs, action_type, bonus, cash, right_percent)
                if amount_sig in fy_dedup_by_amount:
                    dedup_key = fy_dedup_by_amount[amount_sig]
                    sequence_no = int(dedup_key.rsplit(":", 1)[1])
                else:
                    seq_key = (symbol, fy_bs, action_type)
                    sequence_no = action_sequences.get(seq_key, 0) + 1
                    action_sequences[seq_key] = sequence_no
                    dedup_key = f"{fy_bs}:{action_type}:{sequence_no}"
                    fy_dedup_by_amount[amount_sig] = dedup_key
                fy_cleanup_keys.add(
                    (
                        symbol,
                        action_type,
                        bonus,
                        cash,
                        right_percent,
                        announcement_date,
                        book_close_date,
                        dedup_key,
                    )
                )
            else:
                sequence_no = 1
                dedup_key = ":".join(
                    (
                        "unknown",
                        announcement_date.isoformat() if announcement_date else "",
                        action_type,
                        str(bonus or ""),
                        str(cash or ""),
                        str(right_percent or ""),
                    )
                )

            candidate = (
                symbol,
                fy_bs,
                action_type,
                sequence_no,
                bonus,
                cash,
                bool(item.get("cash_is_per_share", False)) if action_type == "dividend" else False,
                right_percent,
                status,
                source_kind,
                announcement_date,
                str(item.get("announcement_time") or "")[:5] or None,
                book_close_date,
                last_trading_day,
                headline,
                dedup_key,
            )
            key = (symbol, dedup_key)
            existing = prepared_actions_by_key.get(key)
            if existing is None:
                prepared_actions_by_key[key] = candidate
            else:
                new_rank = status_rank.get(status, 1)
                old_rank = status_rank.get(existing[8], 1)
                keep_new_status = new_rank >= old_rank
                prefer_new_amounts = new_rank > old_rank or (
                    new_rank == old_rank and source_kind != "corporate_action"
                )
                prepared_actions_by_key[key] = (
                    symbol,
                    fy_bs or existing[1],
                    action_type,
                    existing[3],
                    (bonus if bonus is not None else existing[4])
                    if prefer_new_amounts
                    else (existing[4] if existing[4] is not None else bonus),
                    (cash if cash is not None else existing[5])
                    if prefer_new_amounts
                    else (existing[5] if existing[5] is not None else cash),
                    candidate[6] or existing[6],
                    (right_percent if right_percent is not None else existing[7])
                    if prefer_new_amounts
                    else (existing[7] if existing[7] is not None else right_percent),
                    status if keep_new_status else existing[8],
                    source_kind if keep_new_status else existing[9],
                    announcement_date or existing[10],
                    candidate[11] or existing[11],
                    book_close_date or existing[12],
                    last_trading_day or existing[13],
                    existing[14] or headline,
                    dedup_key,
                )

    for raw_profile in snapshot.get("company_profiles") or []:
        if not isinstance(raw_profile, dict):
            continue
        symbol = str(raw_profile.get("symbol") or "").strip().upper()
        if not symbol:
            continue
        listed_shares = _positive_decimal(raw_profile.get("listed_shares"))
        paid_up_capital = _positive_decimal(raw_profile.get("paid_up_capital"))
        face_value = resolve_face_value(
            raw_profile.get("face_value"),
            paid_up_capital=paid_up_capital,
            listed_shares=listed_shares,
        )
        nepse_security_id = raw_profile.get("nepse_security_id")
        nepse_company_id = raw_profile.get("nepse_company_id")
        isin = str(raw_profile.get("isin") or "").strip() or None
        listing_date = _parse_date(raw_profile.get("listing_date"))
        if (
            face_value is None
            and listed_shares is None
            and paid_up_capital is None
            and nepse_security_id is None
            and nepse_company_id is None
            and isin is None
            and listing_date is None
        ):
            continue
        company_profiles[symbol] = {
            "nepse_security_id": nepse_security_id,
            "nepse_company_id": nepse_company_id,
            "face_value": face_value,
            "listed_shares": listed_shares,
            "paid_up_capital": paid_up_capital,
            "isin": isin,
            "listing_date": listing_date,
        }
        official_name = str(raw_profile.get("name") or symbol).strip()
        if symbol not in company_names or company_names[symbol] == symbol:
            company_names[symbol] = official_name or symbol

    prepared_actions = list(prepared_actions_by_key.values())

    with _connect() as conn:
        with conn.cursor() as cur:
            company_rows = list(company_names.items())
            company_ids: dict[str, int] = {}
            if company_rows:
                cur.execute(
                    """
                    INSERT INTO companies (symbol, name, face_value)
                    VALUES """ + ", ".join(["(%s, %s, NULL)"] * len(company_rows)) + """
                    ON CONFLICT (symbol) DO UPDATE
                        SET name = CASE
                            WHEN EXCLUDED.name <> EXCLUDED.symbol
                              OR companies.name = companies.symbol
                            THEN EXCLUDED.name
                            ELSE companies.name
                        END,
                        updated_at = now()
                    RETURNING id, symbol
                    """,
                    [value for row in company_rows for value in row],
                )
                company_ids = {row["symbol"]: row["id"] for row in cur.fetchall()}

            profile_rows = [
                (
                    symbol,
                    profile["nepse_security_id"],
                    profile["nepse_company_id"],
                    profile["face_value"],
                    profile["listed_shares"],
                    profile["paid_up_capital"],
                    profile["isin"],
                    profile["listing_date"],
                )
                for symbol, profile in company_profiles.items()
            ]
            if profile_rows:
                cur.execute(
                    """
                    UPDATE companies AS c
                    SET nepse_security_id = COALESCE(p.nepse_security_id::BIGINT, c.nepse_security_id),
                        nepse_company_id = COALESCE(p.nepse_company_id::BIGINT, c.nepse_company_id),
                        face_value = COALESCE(p.face_value::NUMERIC, c.face_value),
                        listed_shares = COALESCE(p.listed_shares::NUMERIC, c.listed_shares),
                        paid_up_capital = COALESCE(p.paid_up_capital::NUMERIC, c.paid_up_capital),
                        isin = COALESCE(p.isin::TEXT, c.isin),
                        listing_date = COALESCE(p.listing_date::DATE, c.listing_date),
                        profile_updated_at = now(),
                        updated_at = now()
                    FROM (VALUES """
                    + _bulk_placeholders(len(profile_rows), 8)
                    + """) AS p(
                        symbol, nepse_security_id, nepse_company_id, face_value,
                        listed_shares, paid_up_capital, isin, listing_date
                    )
                    WHERE c.symbol = p.symbol
                    """,
                    [value for row in profile_rows for value in row],
                )

            fy_rows = list(fiscal_years.items())
            fiscal_year_ids: dict[str, int] = {}
            if fy_rows:
                cur.execute(
                    """
                    INSERT INTO fiscal_years (fy_bs, sort_order)
                    VALUES """ + _bulk_placeholders(len(fy_rows), 2) + """
                    ON CONFLICT (fy_bs) DO UPDATE SET sort_order = EXCLUDED.sort_order
                    RETURNING id, fy_bs
                    """,
                    [value for row in fy_rows for value in row],
                )
                fiscal_year_ids = {row["fy_bs"]: row["id"] for row in cur.fetchall()}

            price_rows = [(company_ids[symbol], ltp, last_updated) for symbol, ltp in prices.items()]
            if price_rows:
                cur.execute(
                    """
                    INSERT INTO stock_prices (company_id, ltp, fetched_at)
                    VALUES """ + _bulk_placeholders(len(price_rows), 3) + """
                    ON CONFLICT (company_id) DO UPDATE
                        SET ltp = EXCLUDED.ltp, fetched_at = EXCLUDED.fetched_at
                    """,
                    [value for row in price_rows for value in row],
                )

            cleanup_rows = [
                (
                    company_ids[sym],
                    action_type,
                    bonus,
                    cash,
                    right_percent,
                    ann_date,
                    bc_date,
                    dedup_key,
                )
                for (
                    sym,
                    action_type,
                    bonus,
                    cash,
                    right_percent,
                    ann_date,
                    bc_date,
                    dedup_key,
                ) in fy_cleanup_keys
                if sym in company_ids
            ]
            if cleanup_rows:
                cleanup_tuple = (
                    "(%s::BIGINT, %s, %s::NUMERIC, %s::NUMERIC, %s::NUMERIC, %s::DATE, %s::DATE, %s)"
                )
                cleanup_values = ", ".join([cleanup_tuple] * len(cleanup_rows))
                cur.execute(
                    f"""
                    DELETE FROM corporate_actions AS ca
                    USING (VALUES {cleanup_values})
                        AS v(
                            company_id, action_type, bonus_percent, cash_percent,
                            right_percent, announcement_date, book_close_date, dedup_key
                        )
                    WHERE ca.company_id = v.company_id
                      AND ca.action_type = v.action_type
                      AND ca.dedup_key <> v.dedup_key
                      AND (COALESCE(ca.bonus_percent, 0) = 0) = (COALESCE(v.bonus_percent, 0) = 0)
                      AND (COALESCE(ca.cash_percent, 0) = 0) = (COALESCE(v.cash_percent, 0) = 0)
                      AND (COALESCE(ca.right_percent, 0) = 0) = (COALESCE(v.right_percent, 0) = 0)
                      AND ABS(COALESCE(ca.bonus_percent, 0) - COALESCE(v.bonus_percent, 0)) <= 0.02
                      AND ABS(COALESCE(ca.cash_percent, 0) - COALESCE(v.cash_percent, 0)) <= 0.02
                      AND ABS(COALESCE(ca.right_percent, 0) - COALESCE(v.right_percent, 0)) <= 0.02
                      AND (
                          (
                              ca.fiscal_year_id IS NULL
                              AND (
                                  ca.announcement_date IS NULL
                                  OR v.announcement_date IS NULL
                                  OR ABS(ca.announcement_date - v.announcement_date) <= 120
                              )
                          )
                          OR (
                              (
                                  COALESCE(v.bonus_percent, 0) > 0
                                  OR COALESCE(v.cash_percent, 0) > 0
                                  OR COALESCE(v.right_percent, 0) > 0
                              )
                              AND (
                                  (v.book_close_date IS NOT NULL AND ca.book_close_date = v.book_close_date)
                                  OR (
                                      (ca.book_close_date IS NULL OR v.book_close_date IS NULL)
                                      AND ca.announcement_date IS NOT NULL
                                      AND v.announcement_date IS NOT NULL
                                      AND ABS(ca.announcement_date - v.announcement_date) <= 45
                                  )
                              )
                          )
                      )
                    """,
                    [value for row in cleanup_rows for value in row],
                )

            action_rows = [
                (
                    company_ids[symbol],
                    fiscal_year_ids.get(fy_bs) if fy_bs else None,
                    action_type,
                    sequence_no,
                    bonus,
                    cash,
                    cash_is_per_share,
                    right_percent,
                    status,
                    source_kind,
                    announcement_date,
                    announcement_time,
                    book_close_date,
                    last_trading_day,
                    headline,
                    dedup_key,
                    last_updated,
                )
                for (
                    symbol,
                    fy_bs,
                    action_type,
                    sequence_no,
                    bonus,
                    cash,
                    cash_is_per_share,
                    right_percent,
                    status,
                    source_kind,
                    announcement_date,
                    announcement_time,
                    book_close_date,
                    last_trading_day,
                    headline,
                    dedup_key,
                ) in prepared_actions
            ]
            if action_rows:
                cur.execute(
                    f"""
                    INSERT INTO corporate_actions (
                        company_id, fiscal_year_id, action_type, sequence_no,
                        bonus_percent, cash_percent, cash_is_per_share, right_percent,
                        status, source_kind, announcement_date, announcement_time,
                        book_close_date, last_trading_day, headline, dedup_key,
                        first_fetched_at
                    ) VALUES """ + _bulk_placeholders(len(action_rows), 17) + f"""
                    ON CONFLICT (company_id, dedup_key) DO UPDATE SET
                        fiscal_year_id = COALESCE(EXCLUDED.fiscal_year_id, corporate_actions.fiscal_year_id),
                        sequence_no = EXCLUDED.sequence_no,
                        bonus_percent = {_preserve_rank_column("bonus_percent")},
                        cash_percent = {_preserve_rank_column("cash_percent")},
                        cash_is_per_share = CASE
                            WHEN (CASE corporate_actions.status WHEN 'approved' THEN 3 WHEN 'agm_notice' THEN 2 ELSE 1 END)
                                 > (CASE EXCLUDED.status WHEN 'approved' THEN 3 WHEN 'agm_notice' THEN 2 ELSE 1 END)
                            THEN corporate_actions.cash_is_per_share
                            ELSE corporate_actions.cash_is_per_share OR EXCLUDED.cash_is_per_share
                        END,
                        right_percent = {_preserve_rank_column("right_percent")},
                        status = {_preserve_rank_column("status", allow_ca_overwrite=True)},
                        source_kind = {_preserve_rank_column("source_kind", allow_ca_overwrite=True)},
                        announcement_date = COALESCE(EXCLUDED.announcement_date, corporate_actions.announcement_date),
                        announcement_time = COALESCE(EXCLUDED.announcement_time, corporate_actions.announcement_time),
                        book_close_date = COALESCE(EXCLUDED.book_close_date, corporate_actions.book_close_date),
                        last_trading_day = COALESCE(EXCLUDED.last_trading_day, corporate_actions.last_trading_day),
                        headline = COALESCE(EXCLUDED.headline, corporate_actions.headline),
                        updated_at = now()
                    """,
                    [value for row in action_rows for value in row],
                )

            if update_cursor:
                cur.execute(
                    """
                    INSERT INTO sync_state (
                        id, batch_cursor, total_companies, last_full_success_at, updated_at
                    ) VALUES (1, %s, %s, %s, now())
                    ON CONFLICT (id) DO UPDATE
                        SET batch_cursor = EXCLUDED.batch_cursor,
                            total_companies = EXCLUDED.total_companies,
                            last_full_success_at = EXCLUDED.last_full_success_at,
                            updated_at = now()
                    RETURNING batch_cursor, total_companies, last_full_success_at
                    """,
                    (batch_cursor, total_companies, last_updated),
                )
            else:
                cur.execute(
                    """
                    INSERT INTO sync_state (id, last_full_success_at, updated_at)
                    VALUES (1, %s, now())
                    ON CONFLICT (id) DO UPDATE
                        SET last_full_success_at = EXCLUDED.last_full_success_at,
                            updated_at = now()
                    RETURNING batch_cursor, total_companies, last_full_success_at
                    """,
                    (last_updated,),
                )
            sync_row = cur.fetchone()

    saved_cursor = sync_row["batch_cursor"] if sync_row else batch_cursor
    saved_total = sync_row["total_companies"] if sync_row else total_companies

    return {
        "last_updated": last_updated.isoformat(),
        "batch_cursor": saved_cursor,
        "total_companies": saved_total,
        "items_saved": len(prepared_actions),
        "company_profiles_saved": len(profile_rows),
        "source": "neon",
    }


def load_dividend_snapshot(limit: int = 600) -> dict[str, Any] | None:
    """Read normalized rows as the legacy announcement API response shape."""
    with _connect() as conn:
        state = conn.execute(
            "SELECT batch_cursor, total_companies, last_full_success_at FROM sync_state WHERE id = 1"
        ).fetchone()
        rows = conn.execute(
            """
            SELECT c.symbol, c.name AS company_name, c.face_value, fy.fy_bs AS fiscal_year,
                   ca.bonus_percent, ca.cash_percent, ca.cash_is_per_share,
                   ca.right_percent, ca.book_close_date, ca.last_trading_day,
                   ca.announcement_date, ca.announcement_time, sp.ltp,
                   ca.status, ca.source_kind, ca.headline
            FROM corporate_actions AS ca
            JOIN companies AS c ON c.id = ca.company_id
            LEFT JOIN fiscal_years AS fy ON fy.id = ca.fiscal_year_id
            LEFT JOIN stock_prices AS sp ON sp.company_id = c.id
            ORDER BY ca.announcement_date DESC NULLS LAST,
                     ca.announcement_time DESC NULLS LAST,
                     fy.sort_order DESC NULLS LAST,
                     c.symbol ASC, ca.id DESC
            LIMIT %s
            """,
            (limit,),
        ).fetchall()

    has_sync_progress = bool(
        state
        and (
            state["last_full_success_at"] is not None
            or (state["batch_cursor"] or 0) > 0
            or (state["total_companies"] or 0) > 0
        )
    )
    if not rows and not has_sync_progress:
        return None

    items = []
    for row in rows:
        status = row["status"]
        items.append(
            {
                "symbol": row["symbol"],
                "company_name": row["company_name"],
                "face_value": _float_or_none(row.get("face_value")),
                "fiscal_year": row["fiscal_year"],
                "bonus_percent": _float_or_none(row["bonus_percent"]) or 0.0,
                "cash_percent": _float_or_none(row["cash_percent"]) or 0.0,
                "cash_is_per_share": row["cash_is_per_share"],
                "right_percent": _float_or_none(row["right_percent"]) or 0.0,
                "book_close_date": row["book_close_date"].isoformat() if row["book_close_date"] else None,
                "last_trading_day": row["last_trading_day"].isoformat() if row["last_trading_day"] else None,
                "announcement_date": row["announcement_date"].isoformat() if row["announcement_date"] else None,
                "announcement_time": row["announcement_time"],
                "ltp": _float_or_none(row["ltp"]),
                "status": status,
                "status_label": STATUS_LABELS.get(status, "Proposed"),
                "source_kind": row["source_kind"] or "neon",
                "headline": row["headline"],
            }
        )

    return {
        "last_updated": state["last_full_success_at"].isoformat() if state and state["last_full_success_at"] else None,
        "batch_cursor": state["batch_cursor"] if state else 0,
        "total_companies": state["total_companies"] if state else 0,
        "source": "neon",
        "items": items,
    }


def get_reload_cooldown_remaining(cooldown_seconds: int) -> int:
    """Read the shared manual-reload cooldown from sync_state."""
    with _connect() as conn:
        row = conn.execute(
            """
            SELECT GREATEST(
                0,
                CEIL(EXTRACT(EPOCH FROM (
                    last_reload_at + (%s * INTERVAL '1 second') - now()
                )))
            )::INTEGER AS remaining
            FROM sync_state
            WHERE id = 1
            """,
            (cooldown_seconds,),
        ).fetchone()
    return max(0, int(row["remaining"] or 0)) if row else 0


def reserve_reload_slot(cooldown_seconds: int) -> int:
    """Atomically reserve the shared reload cooldown; return seconds left if busy."""
    with _connect() as conn:
        conn.execute("INSERT INTO sync_state (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
        reserved = conn.execute(
            """
            UPDATE sync_state
            SET last_reload_at = now(), updated_at = now()
            WHERE id = 1
              AND (
                  last_reload_at IS NULL
                  OR last_reload_at <= now() - (%s * INTERVAL '1 second')
              )
            RETURNING id
            """,
            (cooldown_seconds,),
        ).fetchone()
        if reserved:
            return 0
        row = conn.execute(
            """
            SELECT GREATEST(
                0,
                CEIL(EXTRACT(EPOCH FROM (
                    last_reload_at + (%s * INTERVAL '1 second') - now()
                )))
            )::INTEGER AS remaining
            FROM sync_state
            WHERE id = 1
            """,
            (cooldown_seconds,),
        ).fetchone()
    return max(0, int(row["remaining"] or 0)) if row else 0


def _normalize_holiday_rows(
    ad_year: int, items: list[dict[str, Any]]
) -> list[tuple[date, int, str, int | None]]:
    """Normalize NEPSE holiday payloads into deduplicated (date, ad_year, description, nepse_id) rows."""
    seen: set[tuple[date, str]] = set()
    rows: list[tuple[date, int, str, int | None]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        holiday_date = _parse_date(item.get("holidayDate") or item.get("holiday_date"))
        if holiday_date is None or holiday_date.year != ad_year:
            continue
        desc = str(
            item.get("holidayDescription")
            or item.get("description")
            or "NEPSE Holiday"
        ).strip()
        if not desc:
            desc = "NEPSE Holiday"
        key = (holiday_date, desc)
        if key in seen:
            continue
        seen.add(key)
        raw_id = item.get("id") if item.get("id") is not None else item.get("nepse_holiday_id")
        try:
            nepse_id = int(raw_id) if raw_id is not None else None
        except (TypeError, ValueError):
            nepse_id = None
        rows.append((holiday_date, ad_year, desc, nepse_id))
    return rows


def save_nepse_holidays(
    ad_year: int,
    items: list[dict[str, Any]],
    *,
    source: str = "nepse",
) -> dict[str, Any]:
    """Upsert official NEPSE holidays for one AD year and record sync metadata."""
    rows = _normalize_holiday_rows(ad_year, items)
    with _connect() as conn:
        with conn.cursor() as cur:
            if rows:
                cur.execute(
                    """
                    INSERT INTO nepse_holidays (
                        holiday_date, ad_year, description, source, nepse_holiday_id
                    ) VALUES """
                    + _bulk_placeholders(len(rows), 5)
                    + """
                    ON CONFLICT (holiday_date, description) DO UPDATE SET
                        ad_year = EXCLUDED.ad_year,
                        source = EXCLUDED.source,
                        nepse_holiday_id = COALESCE(EXCLUDED.nepse_holiday_id, nepse_holidays.nepse_holiday_id),
                        updated_at = now()
                    """,
                    [
                        value
                        for holiday_date, yr, desc, nepse_id in rows
                        for value in (holiday_date, yr, desc, source, nepse_id)
                    ],
                )
                keep_tuples = ", ".join(["(%s::DATE, %s::TEXT)"] * len(rows))
                cur.execute(
                    f"""
                    DELETE FROM nepse_holidays
                    WHERE ad_year = %s
                      AND source = %s
                      AND (holiday_date, description) NOT IN (VALUES {keep_tuples})
                    """,
                    [
                        ad_year,
                        source,
                        *[val for holiday_date, _, desc, _ in rows for val in (holiday_date, desc)],
                    ],
                )
            else:
                cur.execute(
                    "DELETE FROM nepse_holidays WHERE ad_year = %s AND source = %s",
                    (ad_year, source),
                )

            cur.execute(
                """
                INSERT INTO nepse_holiday_years (ad_year, holiday_count, synced_at)
                VALUES (%s, %s, now())
                ON CONFLICT (ad_year) DO UPDATE SET
                    holiday_count = EXCLUDED.holiday_count,
                    synced_at = now()
                """,
                (ad_year, len(rows)),
            )

    return {
        "ad_year": ad_year,
        "holidays_saved": len(rows),
        "source": "neon",
    }


def load_nepse_holidays(ad_year: int) -> tuple[dict[str, list[str]], datetime | None]:
    """Load NEPSE holidays and last sync time for one AD year from Neon."""
    with _connect() as conn:
        sync_row = conn.execute(
            "SELECT synced_at FROM nepse_holiday_years WHERE ad_year = %s",
            (ad_year,),
        ).fetchone()
        rows = conn.execute(
            """
            SELECT holiday_date, description
            FROM nepse_holidays
            WHERE ad_year = %s
            ORDER BY holiday_date ASC, id ASC
            """,
            (ad_year,),
        ).fetchall()

    by_date: dict[str, list[str]] = {}
    for row in rows:
        hdate = row["holiday_date"]
        date_key = hdate.isoformat() if isinstance(hdate, date) else str(hdate)[:10]
        desc = str(row["description"] or "NEPSE Holiday").strip()
        existing = by_date.setdefault(date_key, [])
        if desc and desc not in existing:
            existing.append(desc)

    synced_at = _parse_datetime(sync_row["synced_at"]) if sync_row else None
    return by_date, synced_at


def get_holiday_year_sync_times(ad_years: list[int]) -> dict[int, datetime]:
    """Return {ad_year: synced_at} for the requested AD years."""
    if not ad_years:
        return {}
    with _connect() as conn:
        rows = conn.execute(
            "SELECT ad_year, synced_at FROM nepse_holiday_years WHERE ad_year = ANY(%s)",
            (list(ad_years),),
        ).fetchall()
    result: dict[int, datetime] = {}
    for row in rows:
        synced_at = _parse_datetime(row.get("synced_at"))
        if synced_at is not None:
            result[int(row["ad_year"])] = synced_at
    return result


def sync_nepse_holidays(
    years: list[int] | None = None,
    *,
    force: bool = False,
    max_age_seconds: int = 12 * 3600,
    migrate: bool = False,
) -> dict[str, Any]:
    """Fetch official NEPSE holidays from nepse_data_api and persist them into Neon."""
    if migrate:
        migrate_database()
    if not database_configured():
        raise RuntimeError("DATABASE_URL is not configured.")

    current_npt_year = datetime.now(ZoneInfo("Asia/Kathmandu")).year
    target_years = sorted(
        {
            int(y)
            for y in (
                years
                if years is not None
                else [current_npt_year - 1, current_npt_year, current_npt_year + 1]
            )
        }
    )
    existing_sync = {} if force else get_holiday_year_sync_times(target_years)
    now_utc = datetime.now(timezone.utc)
    years_to_fetch = [
        yr
        for yr in target_years
        if yr not in existing_sync
        or (now_utc - existing_sync[yr]).total_seconds() >= max_age_seconds
    ]

    if not years_to_fetch:
        return {
            "years_checked": target_years,
            "years_synced": [],
            "holidays_saved": 0,
            "source": "neon",
        }

    nepse = create_nepse_client(timeout=(5.0, 10.0))
    years_synced: list[int] = []
    holidays_saved = 0
    for yr in years_to_fetch:
        raw = nepse.get_holiday_list(year=yr)
        if not isinstance(raw, list):
            raise RuntimeError(f"Unexpected NEPSE holiday list payload for {yr}.")
        saved = save_nepse_holidays(yr, raw)
        years_synced.append(yr)
        holidays_saved += int(saved["holidays_saved"])

    return {
        "years_checked": target_years,
        "years_synced": years_synced,
        "holidays_saved": holidays_saved,
        "source": "neon",
    }


CANONICAL_MARKET_INDICES: tuple[dict[str, Any], ...] = (
    {"nepse_index_id": 58, "name": "NEPSE Index", "category": "index"},
    {"nepse_index_id": 57, "name": "Sensitive Index", "category": "index"},
    {"nepse_index_id": 62, "name": "Float Index", "category": "index"},
    {"nepse_index_id": 63, "name": "Sensitive Float Index", "category": "index"},
    {"nepse_index_id": 51, "name": "Banking SubIndex", "category": "sub_index"},
    {"nepse_index_id": 52, "name": "Hotels And Tourism Index", "category": "sub_index"},
    {"nepse_index_id": 53, "name": "Others Index", "category": "sub_index"},
    {"nepse_index_id": 54, "name": "HydroPower Index", "category": "sub_index"},
    {"nepse_index_id": 55, "name": "Development Bank Index", "category": "sub_index"},
    {"nepse_index_id": 56, "name": "Manufacturing And Processing", "category": "sub_index"},
    {"nepse_index_id": 59, "name": "Non Life Insurance", "category": "sub_index"},
    {"nepse_index_id": 60, "name": "Finance Index", "category": "sub_index"},
    {"nepse_index_id": 61, "name": "Trading Index", "category": "sub_index"},
    {"nepse_index_id": 64, "name": "Microfinance Index", "category": "sub_index"},
    {"nepse_index_id": 65, "name": "Life Insurance", "category": "sub_index"},
    {"nepse_index_id": 66, "name": "Mutual Fund", "category": "sub_index"},
    {"nepse_index_id": 67, "name": "Investment Index", "category": "sub_index"},
)
_MAIN_INDEX_IDS = {57, 58, 62, 63}
_INDEX_META_BY_ID = {int(item["nepse_index_id"]): item for item in CANONICAL_MARKET_INDICES}


def _slugify_index_name(name: str) -> str:
    chars = [ch.lower() if ch.isalnum() else "-" for ch in name.strip()]
    slug = "".join(chars)
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug.strip("-")[:64] or "index"


def _int_or_none(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _normalize_market_index(raw: dict[str, Any], *, default_category: str | None = None) -> dict[str, Any] | None:
    nepse_id = _int_or_none(raw.get("nepse_index_id", raw.get("id")))
    if nepse_id is None:
        return None
    fallback = _INDEX_META_BY_ID.get(nepse_id)
    name = str(raw.get("name") or raw.get("index") or (fallback["name"] if fallback else f"Index {nepse_id}")).strip()
    if not name:
        return None
    category = raw.get("category") or default_category or (
        "index" if nepse_id in _MAIN_INDEX_IDS else "sub_index"
    )
    if category not in ("index", "sub_index"):
        category = "index" if nepse_id in _MAIN_INDEX_IDS else "sub_index"
    slug = str(raw.get("slug") or _slugify_index_name(name)).strip()[:64]
    return {
        "nepse_index_id": nepse_id,
        "name": name,
        "slug": slug,
        "category": category,
    }


def _save_market_indices_conn(conn: Any, indices: list[dict[str, Any]]) -> dict[int, int]:
    """Upsert market_indices rows on an existing DB connection and return {nepse_index_id: db_id}."""
    deduped: dict[int, dict[str, Any]] = {}
    for raw in indices:
        normalized = _normalize_market_index(raw)
        if normalized is not None:
            deduped[normalized["nepse_index_id"]] = normalized
    if not deduped:
        return {}

    ordered = sorted(deduped.values(), key=lambda item: item["nepse_index_id"])
    rows = conn.execute(
        """
        INSERT INTO market_indices (nepse_index_id, name, slug, category)
        VALUES """ + _bulk_placeholders(len(ordered), 4) + """
        ON CONFLICT (nepse_index_id) DO UPDATE SET
            name = EXCLUDED.name,
            slug = EXCLUDED.slug,
            category = EXCLUDED.category,
            is_active = true,
            updated_at = now()
        RETURNING id, nepse_index_id
        """,
        [
            value
            for item in ordered
            for value in (
                item["nepse_index_id"],
                item["name"],
                item["slug"],
                item["category"],
            )
        ],
    ).fetchall()
    return {int(row["nepse_index_id"]): int(row["id"]) for row in rows}


def save_market_indices(indices: list[dict[str, Any]]) -> dict[int, int]:
    """Upsert NEPSE market indices and sub-indices into Neon."""
    with _connect() as conn:
        return _save_market_indices_conn(conn, indices)


def save_index_history(
    rows_by_nepse_id: dict[int, list[dict[str, Any]]],
    *,
    indices: list[dict[str, Any]] | None = None,
    chunk_size: int = 200,
) -> dict[str, Any]:
    """Bulk upsert daily OHLCV history rows for NEPSE indices and sub-indices."""
    now_utc = datetime.now(timezone.utc)
    meta_list: list[dict[str, Any]] = list(indices) if indices else []
    known_ids = {
        _int_or_none(item.get("nepse_index_id", item.get("id"))) for item in meta_list
    }
    for nepse_id in rows_by_nepse_id:
        if int(nepse_id) not in known_ids:
            fallback = _INDEX_META_BY_ID.get(int(nepse_id))
            meta_list.append(
                fallback
                if fallback is not None
                else {"nepse_index_id": int(nepse_id), "name": f"Index {int(nepse_id)}"}
            )

    if not meta_list:
        return {"indices_saved": 0, "rows_saved": 0}

    with _connect() as conn:
        index_id_map = _save_market_indices_conn(conn, meta_list)
        prepared_by_key: dict[tuple[int, date], tuple[Any, ...]] = {}
        for raw_nepse_id, records in rows_by_nepse_id.items():
            nepse_id = int(raw_nepse_id)
            db_index_id = index_id_map.get(nepse_id)
            if db_index_id is None or not isinstance(records, list):
                continue
            for rec in records:
                if not isinstance(rec, dict):
                    continue
                bdate = _parse_date(rec.get("businessDate") or rec.get("business_date"))
                if bdate is None:
                    continue
                prepared_by_key[(db_index_id, bdate)] = (
                    db_index_id,
                    bdate,
                    _number(rec.get("openIndex", rec.get("open_index"))),
                    _number(rec.get("highIndex", rec.get("high_index"))),
                    _number(rec.get("lowIndex", rec.get("low_index"))),
                    _number(rec.get("closingIndex", rec.get("close_index"))),
                    _number(rec.get("absChange", rec.get("abs_change"))),
                    _number(rec.get("percentageChange", rec.get("percent_change"))),
                    _number(rec.get("turnoverValue", rec.get("turnover_value"))),
                    _int_or_none(rec.get("turnoverVolume", rec.get("turnover_volume"))),
                    _int_or_none(rec.get("totalTransaction", rec.get("total_transaction"))),
                    _number(rec.get("fiftyTwoWeekHigh", rec.get("week_52_high"))),
                    _number(rec.get("fiftyTwoWeekLow", rec.get("week_52_low"))),
                    _int_or_none(rec.get("id", rec.get("nepse_history_id"))),
                    now_utc,
                )

        all_rows = list(prepared_by_key.values())
        step = max(1, int(chunk_size))
        for start in range(0, len(all_rows), step):
            batch = all_rows[start : start + step]
            conn.execute(
                """
                INSERT INTO index_history (
                    index_id, business_date,
                    open_index, high_index, low_index, close_index,
                    abs_change, percent_change,
                    turnover_value, turnover_volume, total_transaction,
                    week_52_high, week_52_low,
                    nepse_history_id, fetched_at
                )
                VALUES """ + _bulk_placeholders(len(batch), 15) + """
                ON CONFLICT (index_id, business_date) DO UPDATE SET
                    open_index = COALESCE(EXCLUDED.open_index, index_history.open_index),
                    high_index = COALESCE(EXCLUDED.high_index, index_history.high_index),
                    low_index = COALESCE(EXCLUDED.low_index, index_history.low_index),
                    close_index = COALESCE(EXCLUDED.close_index, index_history.close_index),
                    abs_change = COALESCE(EXCLUDED.abs_change, index_history.abs_change),
                    percent_change = COALESCE(EXCLUDED.percent_change, index_history.percent_change),
                    turnover_value = COALESCE(EXCLUDED.turnover_value, index_history.turnover_value),
                    turnover_volume = COALESCE(EXCLUDED.turnover_volume, index_history.turnover_volume),
                    total_transaction = COALESCE(EXCLUDED.total_transaction, index_history.total_transaction),
                    week_52_high = COALESCE(EXCLUDED.week_52_high, index_history.week_52_high),
                    week_52_low = COALESCE(EXCLUDED.week_52_low, index_history.week_52_low),
                    nepse_history_id = COALESCE(EXCLUDED.nepse_history_id, index_history.nepse_history_id),
                    fetched_at = EXCLUDED.fetched_at,
                    updated_at = now()
                """,
                [value for row in batch for value in row],
            )

    return {
        "indices_saved": len(index_id_map),
        "rows_saved": len(all_rows),
    }


def load_market_indices() -> list[dict[str, Any]]:
    """Load stored NEPSE indices and sub-indices ordered with NEPSE Index first."""
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT mi.id, mi.nepse_index_id, mi.name, mi.slug, mi.category, mi.is_active,
                   MAX(ih.business_date) AS latest_date,
                   COUNT(ih.id) AS history_count
            FROM market_indices AS mi
            LEFT JOIN index_history AS ih ON ih.index_id = mi.id
            WHERE mi.is_active = true
            GROUP BY mi.id
            ORDER BY
                CASE WHEN mi.nepse_index_id = 58 THEN 0
                     WHEN mi.category = 'index' THEN 1
                     ELSE 2 END,
                mi.name ASC
            """
        ).fetchall()
    return [
        {
            "nepse_index_id": int(row["nepse_index_id"]),
            "name": row["name"],
            "slug": row["slug"],
            "category": row["category"],
            "latest_date": row["latest_date"].isoformat() if row["latest_date"] else None,
            "history_count": int(row["history_count"] or 0),
        }
        for row in rows
    ]


def load_index_history(
    nepse_index_id: int | None = None,
    *,
    start_date: str | date | None = None,
    end_date: str | date | None = None,
    limit: int = 500,
) -> list[dict[str, Any]]:
    """Load stored daily OHLCV index history rows from Neon."""
    clauses: list[str] = []
    params: list[Any] = []
    if nepse_index_id is not None:
        clauses.append("mi.nepse_index_id = %s")
        params.append(int(nepse_index_id))
    parsed_start = _parse_date(start_date)
    if parsed_start is not None:
        clauses.append("ih.business_date >= %s")
        params.append(parsed_start)
    parsed_end = _parse_date(end_date)
    if parsed_end is not None:
        clauses.append("ih.business_date <= %s")
        params.append(parsed_end)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    safe_limit = max(1, min(int(limit), 5000))
    params.append(safe_limit)

    with _connect() as conn:
        rows = conn.execute(
            f"""
            SELECT mi.nepse_index_id, mi.name, mi.slug, mi.category,
                   ih.business_date,
                   ih.open_index, ih.high_index, ih.low_index, ih.close_index,
                   ih.abs_change, ih.percent_change,
                   ih.turnover_value, ih.turnover_volume, ih.total_transaction,
                   ih.week_52_high, ih.week_52_low
            FROM index_history AS ih
            JOIN market_indices AS mi ON mi.id = ih.index_id
            {where_sql}
            ORDER BY ih.business_date DESC, mi.nepse_index_id ASC
            LIMIT %s
            """,
            params,
        ).fetchall()

    return [
        {
            "nepse_index_id": int(row["nepse_index_id"]),
            "name": row["name"],
            "slug": row["slug"],
            "category": row["category"],
            "business_date": row["business_date"].isoformat(),
            "open": _float_or_none(row["open_index"]),
            "high": _float_or_none(row["high_index"]),
            "low": _float_or_none(row["low_index"]),
            "close": _float_or_none(row["close_index"]),
            "change": _float_or_none(row["abs_change"]),
            "percent_change": _float_or_none(row["percent_change"]),
            "turnover_value": _float_or_none(row["turnover_value"]),
            "volume": _int_or_none(row["turnover_volume"]),
            "transactions": _int_or_none(row["total_transaction"]),
            "week_52_high": _float_or_none(row["week_52_high"]),
            "week_52_low": _float_or_none(row["week_52_low"]),
        }
        for row in rows
    ]


def _fetch_index_catalog(nepse: Any) -> list[dict[str, Any]]:
    """Return normalized market index + sub-index metadata from NEPSE with canonical fallback."""
    catalog: dict[int, dict[str, Any]] = {
        int(item["nepse_index_id"]): _normalize_market_index(item)  # type: ignore[misc]
        for item in CANONICAL_MARKET_INDICES
    }
    for getter_name, category in (
        ("get_nepse_index", "index"),
        ("get_sub_indices", "sub_index"),
    ):
        getter = getattr(nepse, getter_name, None)
        if not callable(getter):
            continue
        try:
            raw_list = getter()
        except Exception as exc:
            logger.warning("NEPSE %s failed; using canonical index list: %s", getter_name, exc)
            continue
        if isinstance(raw_list, list):
            for entry in raw_list:
                if not isinstance(entry, dict):
                    continue
                normalized = _normalize_market_index(entry, default_category=category)
                if normalized is not None:
                    catalog[normalized["nepse_index_id"]] = normalized
    return sorted(catalog.values(), key=lambda item: item["nepse_index_id"])


def sync_nepse_indices(
    *,
    index_ids: list[int] | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    size: int = 500,
    limit: int | None = 0,
    migrate: bool = False,
    nepse_client: Any = None,
) -> dict[str, Any]:
    """Fetch NEPSE index and sub-index OHLCV history and upsert into Neon."""
    if migrate:
        migrate_database()
    if not database_configured():
        raise RuntimeError("DATABASE_URL is not configured.")

    nepse = nepse_client if nepse_client is not None else create_nepse_client(timeout=(5.0, 15.0))
    catalog = _fetch_index_catalog(nepse)
    if index_ids:
        wanted = {int(i) for i in index_ids}
        selected = [item for item in catalog if item["nepse_index_id"] in wanted]
    else:
        selected = catalog

    effective_start = start_date if start_date is not None else "2000-01-01"
    rows_by_nepse_id: dict[int, list[dict[str, Any]]] = {}
    errors: list[str] = []

    for item in selected:
        nepse_id = int(item["nepse_index_id"])
        try:
            history = nepse.get_index_history(
                nepse_id,
                start_date=effective_start,
                end_date=end_date,
                size=size,
                limit=limit,
                use_cache=False,
            )
            if isinstance(history, list):
                rows_by_nepse_id[nepse_id] = history
            else:
                errors.append(f"{nepse_id}: unexpected payload type {type(history).__name__}")
        except Exception as exc:
            logger.warning("Failed fetching NEPSE index history for %s: %s", nepse_id, exc)
            errors.append(f"{nepse_id}: {exc}")

    saved = save_index_history(rows_by_nepse_id, indices=selected)
    return {
        "indices_checked": len(selected),
        "indices_saved": saved["indices_saved"],
        "rows_saved": saved["rows_saved"],
        "errors": errors,
        "source": "neon",
    }


def _normalize_fiscal_year(value: str) -> str | None:
    parts = value.strip().replace("/", "-").replace("_", "-").split("-")
    parts = [part.strip() for part in parts if part.strip()]
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        return None
    if len(parts[0]) == 2:
        parts[0] = "20" + parts[0]
    if len(parts[1]) == 2 and len(parts[0]) == 4:
        parts[1] = parts[0][:2] + parts[1]
    if len(parts[0]) != 4 or len(parts[1]) != 4:
        return None
    return f"{parts[0]}-{parts[1]}"[:9]


def load_local_env_defaults() -> None:
    """Load local .env.local / .env values into os.environ when not already exported."""
    root_dir = API_DIR.parent
    for filename in (".env.local", ".env"):
        env_path = root_dir / filename
        if not env_path.is_file():
            continue
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            if key.startswith("export "):
                key = key[len("export ") :].strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                val = val[1:-1]
            elif " #" in val:
                val = val.split(" #", 1)[0].rstrip()
            if key and key not in os.environ and val:
                os.environ[key] = val


def sync_database(
    batch_size: int = 50,
    max_batches: int | None = None,
    *,
    migrate: bool = False,
) -> dict[str, Any]:
    """Backfill Neon with live NEPSE disclosures and active equity records."""
    if migrate:
        migrate_database()
    if not database_configured():
        raise RuntimeError("DATABASE_URL is not configured.")
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1.")

    from api.dividends import DividendService, DividendStore

    async def _run_sync() -> dict[str, Any]:
        service = DividendService(store=DividendStore(cache_ttl_seconds=0))
        first = await service.run_scheduled_update(batch_size=batch_size)
        total_companies = int(first.get("total_companies", 0))
        planned = (
            max_batches
            if max_batches is not None
            else max(1, (total_companies + batch_size - 1) // batch_size)
        )
        batches_run = 1
        last = first
        total_errors = int(first.get("errors", 0))
        profiles_saved = int(first.get("company_profiles_saved", 0))

        for _ in range(1, max(1, planned)):
            last = await service.run_scheduled_update(batch_size=batch_size)
            batches_run += 1
            total_errors += int(last.get("errors", 0))
            profiles_saved += int(last.get("company_profiles_saved", 0))

        holiday_summary: dict[str, Any] = {}
        try:
            holiday_summary = await asyncio.to_thread(sync_nepse_holidays)
        except Exception as exc:
            logger.warning("Holiday sync during database sync failed: %s", exc)

        return {
            "batches_run": batches_run,
            "total_items": last["total_items"],
            "total_companies": last["total_companies"],
            "next_cursor": last["next_cursor"],
            "last_updated": last["last_updated"],
            "errors": total_errors,
            "company_profiles_saved": profiles_saved,
            "holidays_synced": holiday_summary.get("holidays_saved", 0),
        }

    return asyncio.run(_run_sync())


def main() -> None:
    parser = argparse.ArgumentParser(description="Initialize or sync the NEPSE Toolkit Neon database.")
    parser.add_argument(
        "command",
        choices=("migrate", "sync", "holidays", "indices"),
        help="Apply schema, backfill announcements, sync NEPSE calendar holidays, or sync NEPSE index OHLCV history into Neon",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=50,
        help="Number of companies per batch when running sync (default: 50)",
    )
    parser.add_argument(
        "--batches",
        type=int,
        default=None,
        help="Optional maximum number of batches for sync (default: one full pass)",
    )
    parser.add_argument(
        "--years",
        type=int,
        nargs="+",
        default=None,
        help="Optional AD years for `holidays` sync (default: previous, current, next AD year)",
    )
    parser.add_argument(
        "--ids",
        type=int,
        nargs="+",
        default=None,
        help="Optional NEPSE index IDs for `indices` sync (default: all 17 indices & sub-indices)",
    )
    parser.add_argument(
        "--start-date",
        type=str,
        default=None,
        help="Optional YYYY-MM-DD start date for `indices` backfill (default: 2000-01-01)",
    )
    parser.add_argument(
        "--end-date",
        type=str,
        default=None,
        help="Optional YYYY-MM-DD end date for `indices` backfill",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force re-fetching NEPSE holidays even if recently synced",
    )
    parser.add_argument(
        "--migrate",
        action="store_true",
        help="Apply schema migrations before running sync",
    )
    args = parser.parse_args()
    load_local_env_defaults()

    if args.command == "migrate":
        migrate_database()
        print(f"Database schema is ready (version {SCHEMA_VERSION}).")
        return

    if args.command == "holidays":
        summary = sync_nepse_holidays(
            years=args.years,
            force=args.force,
            migrate=args.migrate,
        )
        print(
            f"Synced {summary['holidays_saved']} NEPSE holidays for AD year(s) "
            f"{summary['years_synced'] or 'none (already up to date)'}."
        )
        return

    if args.command == "indices":
        summary = sync_nepse_indices(
            index_ids=args.ids,
            start_date=args.start_date,
            end_date=args.end_date,
            migrate=args.migrate,
        )
        print(
            f"Synced {summary['rows_saved']} index OHLCV row(s) across "
            f"{summary['indices_saved']}/{summary['indices_checked']} NEPSE indices"
            + (f" ({len(summary['errors'])} error(s))." if summary["errors"] else ".")
        )
        return

    summary = sync_database(
        batch_size=args.batch_size,
        max_batches=args.batches,
        migrate=args.migrate,
    )
    print(
        f"Synced {summary['total_items']} announcement rows across {summary['batches_run']} batch(es) "
        f"({summary['total_companies']} active companies, {summary['company_profiles_saved']} "
        f"NEPSE company profiles updated, {summary['holidays_synced']} holiday rows synced, "
        f"next cursor {summary['next_cursor']})."
    )


if __name__ == "__main__":
    main()
