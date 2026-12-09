"""Neon PostgreSQL schema management and dividend snapshot persistence."""

from __future__ import annotations

import argparse
import json
import os
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

API_DIR = Path(__file__).resolve().parent
SCHEMA_PATH = API_DIR / "schema.sql"
BUNDLED_DATA_PATH = API_DIR / "data" / "dividends.json"
SCHEMA_VERSION = 1
STATUS_LABELS = {
    "proposed": "Proposed",
    "agm_notice": "AGM Notice",
    "approved": "Approved",
}


def database_configured() -> bool:
    """Whether Neon persistence is enabled for this process."""
    return bool(
        os.environ.get("DATABASE_URL", "").strip()
        or os.environ.get("POSTGRES_URL", "").strip()
    )


def _resolve_database_url(prefer_direct: bool = False) -> str:
    """Return the configured Postgres URL (preferring direct URL for migrations)."""
    candidates = (
        ("DATABASE_URL_UNPOOLED", "POSTGRES_URL_NON_POOLING", "DATABASE_URL", "POSTGRES_URL")
        if prefer_direct
        else ("DATABASE_URL", "POSTGRES_URL")
    )
    for key in candidates:
        value = os.environ.get(key, "").strip()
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
        connect_timeout=15,
        row_factory=dict_row,
    )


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


def save_dividend_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Upsert normalized companies, fiscal years, prices, and actions atomically."""
    items = snapshot.get("items", [])
    if not isinstance(items, list):
        raise ValueError("Snapshot items must be a list.")

    last_updated = _parse_datetime(snapshot.get("last_updated")) or datetime.now(timezone.utc)
    batch_cursor = int(snapshot.get("batch_cursor", 0))
    total_companies = int(snapshot.get("total_companies", 0))
    company_names: dict[str, str] = {}
    fiscal_years: dict[str, int] = {}
    prices: dict[str, Decimal] = {}
    prepared_actions_by_key: dict[tuple[str, str], tuple[Any, ...]] = {}
    action_sequences: dict[tuple[str, str, str], int] = {}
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
            seq_key = (symbol, fy_bs or "", action_type)
            sequence_no = action_sequences.get(seq_key, 0) + 1
            action_sequences[seq_key] = sequence_no
            if fy_bs:
                dedup_key = f"{fy_bs}:{action_type}:{sequence_no}"
            else:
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
                keep_new_status = status_rank.get(status, 1) >= status_rank.get(existing[8], 1)
                prepared_actions_by_key[key] = (
                    symbol,
                    fy_bs or existing[1],
                    action_type,
                    existing[3],
                    bonus if bonus is not None else existing[4],
                    cash if cash is not None else existing[5],
                    candidate[6] or existing[6],
                    right_percent if right_percent is not None else existing[7],
                    status if keep_new_status else existing[8],
                    source_kind if keep_new_status else existing[9],
                    announcement_date or existing[10],
                    candidate[11] or existing[11],
                    book_close_date or existing[12],
                    last_trading_day or existing[13],
                    existing[14] or headline,
                    dedup_key,
                )

    prepared_actions = list(prepared_actions_by_key.values())

    with _connect() as conn:
        with conn.cursor() as cur:
            company_rows = list(company_names.items())
            company_ids: dict[str, int] = {}
            if company_rows:
                cur.execute(
                    """
                    INSERT INTO companies (symbol, name)
                    VALUES """ + _bulk_placeholders(len(company_rows), 2) + """
                    ON CONFLICT (symbol) DO UPDATE
                        SET name = EXCLUDED.name, updated_at = now()
                    RETURNING id, symbol
                    """,
                    [value for row in company_rows for value in row],
                )
                company_ids = {row["symbol"]: row["id"] for row in cur.fetchall()}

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
                    """
                    INSERT INTO corporate_actions (
                        company_id, fiscal_year_id, action_type, sequence_no,
                        bonus_percent, cash_percent, cash_is_per_share, right_percent,
                        status, source_kind, announcement_date, announcement_time,
                        book_close_date, last_trading_day, headline, dedup_key,
                        first_fetched_at
                    ) VALUES """ + _bulk_placeholders(len(action_rows), 17) + """
                    ON CONFLICT (company_id, dedup_key) DO UPDATE SET
                        fiscal_year_id = COALESCE(EXCLUDED.fiscal_year_id, corporate_actions.fiscal_year_id),
                        sequence_no = EXCLUDED.sequence_no,
                        bonus_percent = EXCLUDED.bonus_percent,
                        cash_percent = EXCLUDED.cash_percent,
                        cash_is_per_share = EXCLUDED.cash_is_per_share,
                        right_percent = EXCLUDED.right_percent,
                        status = CASE
                            WHEN CASE corporate_actions.status
                                WHEN 'approved' THEN 3
                                WHEN 'agm_notice' THEN 2
                                ELSE 1
                            END <= CASE EXCLUDED.status
                                WHEN 'approved' THEN 3
                                WHEN 'agm_notice' THEN 2
                                ELSE 1
                            END THEN EXCLUDED.status
                            ELSE corporate_actions.status
                        END,
                        source_kind = EXCLUDED.source_kind,
                        announcement_date = COALESCE(EXCLUDED.announcement_date, corporate_actions.announcement_date),
                        announcement_time = COALESCE(EXCLUDED.announcement_time, corporate_actions.announcement_time),
                        book_close_date = COALESCE(EXCLUDED.book_close_date, corporate_actions.book_close_date),
                        last_trading_day = COALESCE(EXCLUDED.last_trading_day, corporate_actions.last_trading_day),
                        headline = COALESCE(EXCLUDED.headline, corporate_actions.headline),
                        updated_at = now()
                    """,
                    [value for row in action_rows for value in row],
                )

            cur.execute(
                """
                UPDATE sync_state
                SET batch_cursor = %s,
                    total_companies = %s,
                    last_full_success_at = %s,
                    updated_at = now()
                WHERE id = 1
                """,
                (batch_cursor, total_companies, last_updated),
            )

    return {
        "last_updated": last_updated.isoformat(),
        "batch_cursor": batch_cursor,
        "total_companies": total_companies,
        "items_saved": len(prepared_actions),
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
            SELECT c.symbol, c.name AS company_name, fy.fy_bs AS fiscal_year,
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

    if not rows:
        return None

    items = []
    for row in rows:
        status = row["status"]
        items.append(
            {
                "symbol": row["symbol"],
                "company_name": row["company_name"],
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


def seed_bundled_snapshot() -> int:
    """Import the checked-in historical announcement snapshot idempotently."""
    snapshot = json.loads(BUNDLED_DATA_PATH.read_text(encoding="utf-8"))
    saved = save_dividend_snapshot(snapshot)
    return int(saved["items_saved"])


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


def _load_local_env_defaults() -> None:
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
            val = val.strip().strip("'\"")
            if key and key not in os.environ and val:
                os.environ[key] = val


def main() -> None:
    parser = argparse.ArgumentParser(description="Initialize the NEPSE Toolkit Neon database.")
    parser.add_argument("command", choices=("migrate",), help="Apply the database schema")
    parser.add_argument(
        "--seed",
        action="store_true",
        help="Import api/data/dividends.json after applying the schema",
    )
    args = parser.parse_args()
    _load_local_env_defaults()
    migrate_database()
    print("Database schema is ready (version 1).")
    if args.seed:
        print(f"Imported {seed_bundled_snapshot()} action rows from the bundled snapshot.")


if __name__ == "__main__":
    main()
