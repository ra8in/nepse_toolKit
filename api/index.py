"""FastAPI application entrypoint for NEPSE Toolkit (Vercel + local dev)."""

from __future__ import annotations

import asyncio
import hmac
import logging
import os
import sys
from pathlib import Path
from typing import Any

import aiohttp
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from api.db import load_local_env_defaults, sync_nepse_holidays  # noqa: E402

load_local_env_defaults()

from api.cache import UpstashSnapshotCache, redis_configured  # noqa: E402
from api.calendar import (  # noqa: E402
    build_calendar_month,
    clear_holiday_cache,
    clear_index_history_cache,
    sync_nepse_indices_if_due,
)
from api.calculator import (  # noqa: E402
    AdjustmentRequest,
    AdjustmentResponse,
    AveragingRequest,
    AveragingResponse,
    BuySellRequest,
    BuySellResponse,
    DividendRequest,
    DividendResponse,
    calculate_adjustment,
    calculate_averaging,
    calculate_buy_sell,
    calculate_dividend,
    get_rates_metadata,
)
from api.dividends import (  # noqa: E402
    DatabaseUnavailableError,
    DividendService,
    LIVE_FETCH_TIMEOUT_SECONDS,
    ReloadCooldownError,
)
from api.sebon.db import (  # noqa: E402
    database_configured as sebon_database_configured,
    get_snapshot_meta as get_sebon_snapshot_meta,
    load_approved_company_detail as load_sebon_approved_company_detail,
    load_approved_view as load_sebon_approved_view,
    load_pipeline_company_detail as load_sebon_pipeline_company_detail,
    load_pipeline_view as load_sebon_pipeline_view,
    load_public_issues_list as load_sebon_public_issues_list,
)
from api.sebon.service import (  # noqa: E402
    sync_missing_public_issues,
    sync_public_issues,
    sync_sebon_category,
)
from api.sebon.sources import get_source_config as get_sebon_source_config  # noqa: E402

app = FastAPI(
    title="NEPSE Toolkit API",
    description="NEPSE Buy/Sell, Price Adjustment, Dividend, Share Averaging (WACC), and Latest Dividends API.",
    version="1.2.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

logger = logging.getLogger("nepse.api")
dividend_service = DividendService()
redis_cache = UpstashSnapshotCache()
CALENDAR_REDIS_TTL_SECONDS = 30 * 60
SEBON_REDIS_TTL_SECONDS = 6 * 60 * 60
PUBLIC_ISSUES_REDIS_TTL_SECONDS = 60 * 60
ANNOUNCEMENTS_CACHE_CONTROL = (
    "public, max-age=0, s-maxage=60, stale-while-revalidate=120"
)
ANNOUNCEMENTS_PURGE_CACHE_CONTROL = (
    "public, max-age=0, s-maxage=900, stale-while-revalidate=86400"
)
COMPANY_PROFILE_CACHE_CONTROL = (
    "public, max-age=0, s-maxage=300, stale-while-revalidate=900"
)
COMPANY_PROFILE_PURGE_CACHE_CONTROL = (
    "public, max-age=0, s-maxage=3600, stale-while-revalidate=86400"
)
COMPANY_EMPTY_CACHE_CONTROL = (
    "public, max-age=0, s-maxage=60, stale-while-revalidate=60"
)


def _vercel_purge_config() -> tuple[str, str, str | None, str | None] | None:
    """Return Vercel Edge Cache purge credentials when both token and project are set."""
    token = os.environ.get("VERCEL_TOKEN", "").strip()
    project = (
        os.environ.get("VERCEL_PROJECT_ID", "").strip()
        or os.environ.get("VERCEL_PROJECT_NAME", "").strip()
    )
    if not token or not project:
        return None
    team_id = os.environ.get("VERCEL_TEAM_ID", "").strip() or None
    vercel_env = os.environ.get("VERCEL_ENV", "").strip().lower()
    target = vercel_env if vercel_env in {"production", "preview"} else None
    return token, project, team_id, target


def get_announcements_cache_control() -> str:
    """Choose CDN cache policy based on purge and Redis configuration."""
    if _vercel_purge_config() is not None:
        return ANNOUNCEMENTS_PURGE_CACHE_CONTROL
    if redis_configured():
        return "no-store"
    return ANNOUNCEMENTS_CACHE_CONTROL


def get_company_profile_cache_control(has_items: bool) -> str:
    """Return CDN cache policy for a company history response."""
    if _vercel_purge_config() is not None:
        return (
            COMPANY_PROFILE_PURGE_CACHE_CONTROL
            if has_items
            else COMPANY_EMPTY_CACHE_CONTROL
        )
    if redis_configured():
        return "no-store"
    if not has_items:
        return COMPANY_EMPTY_CACHE_CONTROL
    return COMPANY_PROFILE_CACHE_CONTROL


def _public_origin_from_request(request: Request) -> str | None:
    """Resolve the public HTTPS origin on Vercel production deployments for cache warming."""
    if not os.environ.get("VERCEL") or os.environ.get("VERCEL_ENV") != "production":
        return None
    host = (
        request.headers.get("x-forwarded-host")
        or request.headers.get("host")
        or ""
    ).split(",", 1)[0].strip()
    if not host or "/" in host or "@" in host or " " in host:
        return None
    proto = (
        request.headers.get("x-forwarded-proto") or request.url.scheme or "https"
    ).split(",", 1)[0].strip().lower()
    if proto not in {"http", "https"}:
        proto = "https"
    return f"{proto}://{host}"


async def _refresh_edge_cache_and_snapshot(
    tags: list[str], *, public_origin: str | None = None
) -> bool:
    """Purge Vercel CDN cache tags after DB writes and optionally warm the announcements snapshot."""
    config = _vercel_purge_config()
    if config is None or not tags:
        return False

    token, project, team_id, target = config
    params: dict[str, str] = {"projectIdOrName": project}
    if team_id:
        params["teamId"] = team_id
    body: dict[str, Any] = {"tags": tags}
    if target:
        body["target"] = target

    purged = False
    timeout = aiohttp.ClientTimeout(total=3.0)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                "https://api.vercel.com/v1/edge-cache/dangerously-delete-by-tags",
                params=params,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                json=body,
            ) as resp:
                if 200 <= resp.status < 300:
                    purged = True
                else:
                    text = await resp.text()
                    logger.warning(
                        "Vercel edge cache purge returned %s: %s",
                        resp.status,
                        text[:200],
                    )

            if purged and public_origin and "dividends" in tags:
                # Wait briefly for ~300ms global tag propagation, then warm the fresh snapshot.
                await asyncio.sleep(0.35)
                try:
                    async with session.get(f"{public_origin}/api/dividends") as warm_resp:
                        await warm_resp.read()
                except Exception:
                    logger.debug("Warm-up fetch after cache purge failed", exc_info=True)
    except Exception:
        logger.warning("Failed to purge Vercel edge cache tags %s", tags, exc_info=True)

    return purged


def _public_dividend_payload(data: dict[str, Any]) -> dict[str, Any]:
    """Remove implementation details from dividend responses sent to browsers."""
    public_data = {key: value for key, value in data.items() if key != "source"}
    items = public_data.get("items")
    if isinstance(items, list):
        public_data["items"] = [
            {key: value for key, value in item.items() if key != "source_kind"}
            if isinstance(item, dict)
            else item
            for item in items
        ]
    return public_data


class ReloadDividendsRequest(BaseModel):
    """Optional payload for live NEPSE reload."""

    model_config = ConfigDict(extra="forbid")
    symbol: str | None = None


def _clean_error_message(raw_msg: str, err_type: str, field_name: str) -> str:
    """Convert Pydantic validation errors into clear user-facing messages."""
    if raw_msg.startswith("Value error, "):
        return raw_msg[len("Value error, ") :]
    if err_type == "missing":
        label = field_name.replace("_", " ").capitalize()
        return f"{label} is required."
    if err_type == "extra_forbidden":
        return f"Unexpected field '{field_name}'."
    return raw_msg


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """Return structured per-field errors alongside FastAPI's standard detail list."""
    field_errors: dict[str, str] = {}
    cleaned_detail: list[dict[str, Any]] = []

    for err in exc.errors():
        loc = [str(part) for part in err.get("loc", []) if part != "body"]
        field_name = loc[-1] if loc else "input"
        clean_msg = _clean_error_message(
            str(err.get("msg", "Invalid input.")),
            str(err.get("type", "")),
            field_name,
        )
        if field_name not in field_errors:
            field_errors[field_name] = clean_msg
        cleaned_detail.append(
            {
                "loc": err.get("loc", []),
                "msg": clean_msg,
                "type": err.get("type", "value_error"),
            }
        )

    summary = " ".join(field_errors.values()) if field_errors else "Invalid input."
    return JSONResponse(
        status_code=422,
        content={
            "message": summary,
            "errors": field_errors,
            "detail": cleaned_detail,
        },
    )


@app.exception_handler(Exception)
async def unexpected_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Keep unexpected exception details in server logs, never in public responses."""
    logger.error(
        "Unhandled application error",
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    return JSONResponse(
        status_code=500,
        content={"message": "Something went wrong. Please try again later."},
        headers={"Cache-Control": "no-store"},
    )


@app.middleware("http")
async def prevent_caching_update_responses(request: Request, call_next) -> Response:
    """Never cache manual or scheduled update results, including framework errors."""
    response = await call_next(request)
    if request.url.path.rstrip("/") in {"/api/dividends/reload", "/api/dividends/cron"} or request.url.path.rstrip("/").endswith("/check-updates"):
        response.headers["Cache-Control"] = "no-store"
    return response


def verify_cron_secret(authorization: str | None = Header(default=None)) -> None:
    """Protect scheduled update endpoint so visitors cannot trigger it."""
    secret = os.environ.get("CRON_SECRET", "").strip()
    expected = f"Bearer {secret}"
    if not secret or not authorization or not hmac.compare_digest(authorization, expected):
        raise HTTPException(status_code=401, detail="Unauthorized.")


@app.get("/api/health")
def health_check() -> dict[str, str]:
    """Liveness check endpoint."""
    return {"status": "ok", "service": "nepse-toolkit"}


@app.get("/api/rates")
def read_rates() -> dict[str, Any]:
    """Return current NEPSE commission slabs, fees, and tax rules."""
    return get_rates_metadata()


@app.post("/api/buy-sell", response_model=BuySellResponse)
def post_buy_sell(payload: BuySellRequest) -> BuySellResponse:
    """Calculate NEPSE buy cost or sell net receivable, CGT, profit, and break-even."""
    return calculate_buy_sell(payload)


@app.post("/api/adjustment", response_model=AdjustmentResponse)
def post_adjustment(payload: AdjustmentRequest) -> AdjustmentResponse:
    """Calculate NEPSE book-closure adjusted price for Bonus OR Right share."""
    return calculate_adjustment(payload)


@app.post("/api/dividend", response_model=DividendResponse)
def post_dividend(payload: DividendRequest) -> DividendResponse:
    """Calculate NEPSE bonus units, 5% dividend tax, and net cash or tax payable."""
    return calculate_dividend(payload)


@app.post("/api/averaging", response_model=AveragingResponse)
def post_averaging(payload: AveragingRequest) -> AveragingResponse:
    """Calculate updated WACC across multiple buy and bonus/right/IPO lots."""
    return calculate_averaging(payload)


@app.get("/api/calendar")
async def get_nepse_calendar(
    mode: str = "bs",
    year: int | None = None,
    month: int | None = None,
) -> JSONResponse:
    """Return a BS- or AD-primary NEPSE calendar month with dual dates and official holidays."""
    cache_key = f"nepse:calendar:v1:{mode.lower()}:{year or 'cur'}:{month or 'cur'}"
    cached = await redis_cache.get_json(cache_key)
    if isinstance(cached, dict):
        return JSONResponse(
            status_code=200,
            content=cached,
            headers={
                "Cache-Control": "public, max-age=0, s-maxage=1800, stale-while-revalidate=86400",
                "Vercel-Cache-Tag": "calendar",
            },
        )
    try:
        payload = await asyncio.to_thread(
            build_calendar_month,
            year=year,
            month=month,
            mode=mode,
        )
    except ValueError as exc:
        return JSONResponse(
            status_code=400,
            content={"message": str(exc)},
            headers={"Cache-Control": "no-store"},
        )
    await redis_cache.set_json(cache_key, payload, ttl_seconds=CALENDAR_REDIS_TTL_SECONDS)
    return JSONResponse(
        status_code=200,
        content=payload,
        headers={
            "Cache-Control": "public, max-age=0, s-maxage=1800, stale-while-revalidate=86400",
            "Vercel-Cache-Tag": "calendar",
        },
    )


@app.api_route(
    "/api/calendar/cron",
    methods=["GET", "POST"],
    dependencies=[Depends(verify_cron_secret)],
)
async def run_calendar_cron(request: Request) -> JSONResponse:
    """Scheduled update: sync official NEPSE holidays into Neon and purge calendar cache."""
    try:
        result = await asyncio.to_thread(sync_nepse_holidays, force=True)
        clear_holiday_cache()
        await redis_cache.delete_by_prefix("nepse:calendar:v1:")
        await _refresh_edge_cache_and_snapshot(
            ["calendar"],
            public_origin=_public_origin_from_request(request),
        )
        return JSONResponse(status_code=200, content=result)
    except RuntimeError as exc:
        return JSONResponse(
            status_code=503,
            content={"status": "failed", "message": str(exc)},
        )
    except Exception:
        logger.exception("Unexpected error during calendar holiday sync")
        return JSONResponse(
            status_code=502,
            content={"status": "failed", "message": "Calendar holiday sync failed."},
        )


@app.api_route(
    "/api/indices/cron",
    methods=["GET", "POST"],
    dependencies=[Depends(verify_cron_secret)],
)
async def run_indices_cron(
    request: Request,
    force: bool = False,
) -> JSONResponse:
    """Scheduled update: sync recent NEPSE index OHLCV rows after 3:05 PM NPT on trading days."""
    try:
        result = await asyncio.wait_for(
            asyncio.to_thread(
                sync_nepse_indices_if_due,
                force=force,
                require_after_close=True,
                use_live_holidays=True,
            ),
            timeout=LIVE_FETCH_TIMEOUT_SECONDS,
        )
        if result.get("synced"):
            clear_index_history_cache()
            await redis_cache.delete_by_prefix("nepse:calendar:v1:")
            await _refresh_edge_cache_and_snapshot(
                ["calendar"],
                public_origin=_public_origin_from_request(request),
            )
        return JSONResponse(status_code=200, content=result)
    except RuntimeError as exc:
        return JSONResponse(
            status_code=503,
            content={"status": "failed", "message": str(exc)},
        )
    except Exception:
        logger.exception("Unexpected error during NEPSE index sync")
        return JSONResponse(
            status_code=502,
            content={"status": "failed", "message": "NEPSE index sync failed."},
        )


@app.get("/api/dividends")
async def get_saved_dividends() -> JSONResponse:
    """Return latest saved dividends from Neon."""
    try:
        data = await dividend_service.get_saved_dividends()
        return JSONResponse(
            status_code=200,
            content=_public_dividend_payload(data),
            headers={
                "Cache-Control": get_announcements_cache_control(),
                "Vercel-Cache-Tag": "dividends",
            },
        )
    except DatabaseUnavailableError:
        return JSONResponse(
            status_code=503,
            content={"message": "Announcements are temporarily unavailable. Please try again later."},
            headers={"Cache-Control": "no-store"},
        )


@app.get("/api/company/{symbol}")
async def get_company_profile(symbol: str) -> JSONResponse:
    """Return one company's saved announcement history with a longer CDN cache."""
    if not symbol.isascii() or not symbol.isalpha():
        return JSONResponse(
            status_code=404,
            content={
                "message": "Enter a valid stock symbol using letters only (for example, NABIL)."
            },
            headers={"Cache-Control": "no-store"},
        )

    try:
        # Use Redis when configured and skip local process memory so reads stay fresh across instances.
        data = await dividend_service.store.load(use_memory_cache=False)
        clean_symbol = symbol.upper()
        items = [
            item
            for item in data.get("items", [])
            if str(item.get("symbol") or "").upper() == clean_symbol
        ]
        payload = {
            "last_updated": data.get("last_updated"),
            "items": items,
        }
        return JSONResponse(
            status_code=200,
            content=_public_dividend_payload(payload),
            headers={
                "Cache-Control": get_company_profile_cache_control(bool(items)),
                "Vercel-Cache-Tag": f"companies, company-{clean_symbol}",
            },
        )
    except DatabaseUnavailableError:
        return JSONResponse(
            status_code=503,
            content={"message": "Company history is temporarily unavailable. Please try again later."},
            headers={"Cache-Control": "no-store"},
        )


@app.post("/api/dividends/reload")
async def post_reload_dividends(
    request: Request,
    payload: ReloadDividendsRequest | None = None,
) -> JSONResponse:
    """Reload live NEPSE announcements (or one symbol) with cooldown and save merged results."""
    symbol = payload.symbol if payload else None
    try:
        data = await dividend_service.reload_live(symbol=symbol)
        if data.get("saved"):
            reloaded_symbol = data.get("reloaded_symbol")
            tags = (
                ["dividends", f"company-{reloaded_symbol}"]
                if reloaded_symbol
                else ["dividends", "companies"]
            )
            await _refresh_edge_cache_and_snapshot(
                tags,
                public_origin=_public_origin_from_request(request),
            )
        # Also run daily NEPSE index sync once per trading day after 3:40 PM NPT.
        try:
            indices_sync = await asyncio.wait_for(
                asyncio.to_thread(
                    sync_nepse_indices_if_due,
                    require_after_close=True,
                    after_close_time=(15, 40),
                    use_live_holidays=False,
                ),
                timeout=LIVE_FETCH_TIMEOUT_SECONDS,
            )
            if indices_sync.get("synced"):
                clear_index_history_cache()
                await _refresh_edge_cache_and_snapshot(
                    ["calendar"],
                    public_origin=_public_origin_from_request(request),
                )
            data["indices_sync"] = indices_sync
        except Exception:
            logger.warning("NEPSE index sync during Check Updates failed", exc_info=True)
        return JSONResponse(
            status_code=200,
            content=_public_dividend_payload(data),
            headers={"Cache-Control": "no-store"},
        )
    except DatabaseUnavailableError:
        return JSONResponse(
            status_code=503,
            content={"message": "Announcements could not be refreshed right now. Please try again later."},
            headers={"Cache-Control": "no-store"},
        )
    except ReloadCooldownError as exc:
        return JSONResponse(
            status_code=429,
            content={
                "message": f"Please wait {exc.remaining_seconds} seconds before checking again.",
                "cooldown_remaining_seconds": exc.remaining_seconds,
            },
        )
    except ValueError:
        return JSONResponse(
            status_code=404,
            content={
                "message": "Enter a valid stock symbol using letters only (for example, NABIL)."
            },
        )
    except Exception:
        logger.exception("Unexpected error while refreshing announcements")
        return JSONResponse(
            status_code=502,
            content={
                "message": "Could not refresh announcements right now. Your current list is unchanged.",
            },
        )


@app.api_route(
    "/api/dividends/cron",
    methods=["GET", "POST"],
    dependencies=[Depends(verify_cron_secret)],
)
async def run_dividends_cron(request: Request) -> JSONResponse:
    """Scheduled update: fetch latest NEPSE disclosures and holidays and persist them in Neon."""
    try:
        result = await dividend_service.run_scheduled_update()
        holiday_years_synced: list[int] = []
        try:
            holiday_sync = await asyncio.to_thread(sync_nepse_holidays)
            holiday_years_synced = list(holiday_sync.get("years_synced") or [])
            if holiday_years_synced:
                clear_holiday_cache()
            result["holidays_synced"] = holiday_sync.get("holidays_saved", 0)
        except Exception:
            logger.warning("Holiday sync during dividends cron failed", exc_info=True)
        await _refresh_edge_cache_and_snapshot(
            ["dividends", "companies"],
            public_origin=_public_origin_from_request(request),
        )
        if holiday_years_synced:
            await _refresh_edge_cache_and_snapshot(
                ["calendar"],
                public_origin=_public_origin_from_request(request),
            )
        return JSONResponse(status_code=200, content=_public_dividend_payload(result))
    except DatabaseUnavailableError:
        return JSONResponse(
            status_code=503,
            content={
                "status": "failed",
                "message": "The scheduled update could not be completed.",
            },
        )
    except Exception:
        logger.exception("Unexpected error during scheduled announcement update")
        return JSONResponse(
            status_code=502,
            content={
                "status": "failed",
                "message": "The scheduled update could not be completed.",
            },
        )


PUBLIC_ISSUES_CHECK_COOLDOWN_SECONDS = 60
_public_issues_last_checked: dict[str, float] = {}


@app.post("/api/public-issues/check-updates")
async def post_public_issues_check_updates(
    request: Request,
    issue_type: str = "ipo",
) -> JSONResponse:
    """Independent Public Issue update check: only scrapes approved symbols missing dates."""
    clean_type = issue_type.strip().lower()
    if clean_type not in {"ipo", "fpo", "right"}:
        return JSONResponse(
            status_code=400,
            content={"message": "Use issue_type='ipo', 'fpo', or 'right'."},
            headers={"Cache-Control": "no-store"},
        )
    if not sebon_database_configured():
        return JSONResponse(
            status_code=503,
            content={"message": "Public Issue data is temporarily unavailable."},
            headers={"Cache-Control": "no-store"},
        )

    import time

    now_ts = time.monotonic()
    last_ts = _public_issues_last_checked.get(clean_type, 0.0)
    elapsed = now_ts - last_ts
    if last_ts > 0 and elapsed < PUBLIC_ISSUES_CHECK_COOLDOWN_SECONDS:
        remaining = max(1, int(PUBLIC_ISSUES_CHECK_COOLDOWN_SECONDS - elapsed))
        return JSONResponse(
            status_code=429,
            content={
                "message": f"Please wait {remaining}s before checking again.",
                "cooldown_remaining_seconds": remaining,
            },
            headers={"Cache-Control": "no-store"},
        )

    try:
        _public_issues_last_checked[clean_type] = now_ts
        result = await asyncio.to_thread(sync_missing_public_issues, clean_type)
        if result.get("records_saved", 0) > 0:
            await redis_cache.delete_by_prefix("nepse:public-issues:v1:")
            await redis_cache.delete_by_prefix(f"nepse:sebon:v1:{clean_type}:approved:")
            await redis_cache.delete_by_prefix("nepse:calendar:v1:")
            await _refresh_edge_cache_and_snapshot(
                ["sebon", "public-issues", f"sebon-{clean_type}"],
                public_origin=_public_origin_from_request(request),
            )
        return JSONResponse(
            status_code=200,
            content=result,
            headers={"Cache-Control": "no-store"},
        )
    except Exception:
        logger.exception("Unexpected error during public-issues check-updates for %s", clean_type)
        return JSONResponse(
            status_code=502,
            content={"message": "Could not check public issue updates right now."},
            headers={"Cache-Control": "no-store"},
        )


@app.get("/api/public-issues")
async def get_public_issues(issue_type: str = "ipo") -> JSONResponse:
    """Return approved companies grouped by General / Foreign / Local public issue schedule."""
    clean_type = issue_type.strip().lower()
    if clean_type not in {"ipo", "fpo", "right"}:
        return JSONResponse(
            status_code=400,
            content={"message": "Use issue_type='ipo', 'fpo', or 'right'."},
            headers={"Cache-Control": "no-store"},
        )
    if not sebon_database_configured():
        return JSONResponse(
            status_code=503,
            content={"message": "Public issue data is temporarily unavailable."},
            headers={"Cache-Control": "no-store"},
        )
    cache_key = f"nepse:public-issues:v1:{clean_type}"
    cached = await redis_cache.get_json(cache_key)
    if isinstance(cached, dict):
        return JSONResponse(
            status_code=200,
            content=cached,
            headers={
                "Cache-Control": "public, max-age=0, s-maxage=900, stale-while-revalidate=86400",
                "Vercel-Cache-Tag": f"sebon, public-issues, sebon-{clean_type}",
            },
        )
    try:
        payload = await asyncio.to_thread(load_sebon_public_issues_list, clean_type)
        await redis_cache.set_json(cache_key, payload, ttl_seconds=PUBLIC_ISSUES_REDIS_TTL_SECONDS)
        return JSONResponse(
            status_code=200,
            content=payload,
            headers={
                "Cache-Control": "public, max-age=0, s-maxage=900, stale-while-revalidate=86400",
                "Vercel-Cache-Tag": f"sebon, public-issues, sebon-{clean_type}",
            },
        )
    except Exception:
        logger.exception("Failed loading public issues list for %s", clean_type)
        return JSONResponse(
            status_code=503,
            content={"message": "Public issue data is temporarily unavailable."},
            headers={"Cache-Control": "no-store"},
        )


@app.get("/api/sebon/{category}/pipeline/{symbol}")
async def get_sebon_pipeline_company(category: str, symbol: str) -> JSONResponse:
    """Return full details for one SEBON pipeline company by symbol."""
    clean_category = category.strip().lower()
    clean_symbol = symbol.strip().upper()
    if get_sebon_source_config(clean_category) is None:
        return JSONResponse(
            status_code=404,
            content={"message": f"Unknown SEBON category '{category}'."},
            headers={"Cache-Control": "no-store"},
        )
    if not clean_symbol or not clean_symbol.replace("-", "").isalnum():
        return JSONResponse(
            status_code=404,
            content={"message": "Invalid company symbol."},
            headers={"Cache-Control": "no-store"},
        )
    if not sebon_database_configured():
        return JSONResponse(
            status_code=503,
            content={"message": "SEBON Pipeline data is temporarily unavailable."},
            headers={"Cache-Control": "no-store"},
        )

    cache_key = f"nepse:sebon:v1:{clean_category}:pipeline:{clean_symbol}"
    cached = await redis_cache.get_json(cache_key)
    if isinstance(cached, dict):
        return JSONResponse(
            status_code=200,
            content=cached,
            headers={
                "Cache-Control": "public, max-age=0, s-maxage=900, stale-while-revalidate=86400",
                "Vercel-Cache-Tag": f"sebon, sebon-{clean_category}, sebon-{clean_symbol}",
            },
        )

    try:
        payload = await asyncio.to_thread(
            load_sebon_pipeline_company_detail,
            clean_category,
            clean_symbol,
        )
        if not payload:
            return JSONResponse(
                status_code=404,
                content={"message": f"Pipeline company '{clean_symbol}' not found."},
                headers={"Cache-Control": "no-store"},
            )
        await redis_cache.set_json(cache_key, payload, ttl_seconds=SEBON_REDIS_TTL_SECONDS)
        return JSONResponse(
            status_code=200,
            content=payload,
            headers={
                "Cache-Control": "public, max-age=0, s-maxage=900, stale-while-revalidate=86400",
                "Vercel-Cache-Tag": f"sebon, sebon-{clean_category}, sebon-{clean_symbol}",
            },
        )
    except Exception:
        logger.exception("Failed loading SEBON %s/pipeline/%s", clean_category, clean_symbol)
        return JSONResponse(
            status_code=503,
            content={"message": "SEBON Pipeline data is temporarily unavailable."},
            headers={"Cache-Control": "no-store"},
        )


@app.get("/api/sebon/{category}/approved/{symbol}")
async def get_sebon_approved_company(category: str, symbol: str) -> JSONResponse:
    """Return full details for one SEBON approved company by symbol."""
    clean_category = category.strip().lower()
    clean_symbol = symbol.strip().upper()
    if get_sebon_source_config(clean_category) is None:
        return JSONResponse(
            status_code=404,
            content={"message": f"Unknown SEBON category '{category}'."},
            headers={"Cache-Control": "no-store"},
        )
    if not clean_symbol or not clean_symbol.replace("-", "").isalnum():
        return JSONResponse(
            status_code=404,
            content={"message": "Invalid company symbol."},
            headers={"Cache-Control": "no-store"},
        )
    if not sebon_database_configured():
        return JSONResponse(
            status_code=503,
            content={"message": "SEBON Pipeline data is temporarily unavailable."},
            headers={"Cache-Control": "no-store"},
        )

    cache_key = f"nepse:sebon:v1:{clean_category}:approved:{clean_symbol}"
    cached = await redis_cache.get_json(cache_key)
    if isinstance(cached, dict):
        return JSONResponse(
            status_code=200,
            content=cached,
            headers={
                "Cache-Control": "public, max-age=0, s-maxage=900, stale-while-revalidate=86400",
                "Vercel-Cache-Tag": f"sebon, sebon-{clean_category}, sebon-{clean_symbol}",
            },
        )

    try:
        payload = await asyncio.to_thread(
            load_sebon_approved_company_detail,
            clean_category,
            clean_symbol,
        )
        if not payload:
            return JSONResponse(
                status_code=404,
                content={"message": f"Approved company '{clean_symbol}' not found."},
                headers={"Cache-Control": "no-store"},
            )
        await redis_cache.set_json(cache_key, payload, ttl_seconds=SEBON_REDIS_TTL_SECONDS)
        return JSONResponse(
            status_code=200,
            content=payload,
            headers={
                "Cache-Control": "public, max-age=0, s-maxage=900, stale-while-revalidate=86400",
                "Vercel-Cache-Tag": f"sebon, sebon-{clean_category}, sebon-{clean_symbol}",
            },
        )
    except Exception:
        logger.exception("Failed loading SEBON %s/approved/%s", clean_category, clean_symbol)
        return JSONResponse(
            status_code=503,
            content={"message": "SEBON Pipeline data is temporarily unavailable."},
            headers={"Cache-Control": "no-store"},
        )


@app.get("/api/sebon/{category}/{feed}")
async def get_sebon_feed(category: str, feed: str) -> JSONResponse:
    """Return saved SEBON pipeline or approved data for a category (e.g. ipo)."""
    clean_category = category.strip().lower()
    clean_feed = feed.strip().lower()
    if get_sebon_source_config(clean_category) is None:
        return JSONResponse(
            status_code=404,
            content={"message": f"Unknown SEBON category '{category}'."},
            headers={"Cache-Control": "no-store"},
        )
    if clean_feed not in {"pipeline", "approved"}:
        return JSONResponse(
            status_code=404,
            content={"message": f"Unknown SEBON feed '{feed}'. Use 'pipeline' or 'approved'."},
            headers={"Cache-Control": "no-store"},
        )
    if not sebon_database_configured():
        return JSONResponse(
            status_code=503,
            content={"message": "SEBON Pipeline data is temporarily unavailable."},
            headers={"Cache-Control": "no-store"},
        )

    cache_key = f"nepse:sebon:v1:{clean_category}:{clean_feed}"
    cached = await redis_cache.get_json(cache_key)
    if isinstance(cached, dict):
        return JSONResponse(
            status_code=200,
            content=cached,
            headers={
                "Cache-Control": "public, max-age=0, s-maxage=900, stale-while-revalidate=86400",
                "Vercel-Cache-Tag": f"sebon, sebon-{clean_category}",
            },
        )

    try:
        payload = await asyncio.to_thread(
            load_sebon_pipeline_view if clean_feed == "pipeline" else load_sebon_approved_view,
            clean_category,
        )
        await redis_cache.set_json(cache_key, payload, ttl_seconds=SEBON_REDIS_TTL_SECONDS)
        return JSONResponse(
            status_code=200,
            content=payload,
            headers={
                "Cache-Control": "public, max-age=0, s-maxage=900, stale-while-revalidate=86400",
                "Vercel-Cache-Tag": f"sebon, sebon-{clean_category}",
            },
        )
    except Exception:
        logger.exception("Failed loading SEBON %s/%s from Neon", clean_category, clean_feed)
        return JSONResponse(
            status_code=503,
            content={"message": "SEBON Pipeline data is temporarily unavailable."},
            headers={"Cache-Control": "no-store"},
        )


SEBON_CHECK_COOLDOWN_SECONDS = 60


@app.post("/api/sebon/{category}/check-updates")
async def post_sebon_check_updates(request: Request, category: str) -> JSONResponse:
    """Independent SEBON update check: parses PDFs only if SEBON published a new date/file."""
    clean_category = category.strip().lower()
    if get_sebon_source_config(clean_category) is None:
        return JSONResponse(
            status_code=404,
            content={"message": f"Unknown SEBON category '{category}'."},
            headers={"Cache-Control": "no-store"},
        )
    if not sebon_database_configured():
        return JSONResponse(
            status_code=503,
            content={"message": "SEBON Pipeline is temporarily unavailable."},
            headers={"Cache-Control": "no-store"},
        )

    try:
        meta = await asyncio.to_thread(get_sebon_snapshot_meta, clean_category, "pipeline")
        if meta and meta.get("last_checked_at"):
            from datetime import datetime, timezone

            elapsed = (datetime.now(timezone.utc) - meta["last_checked_at"]).total_seconds()
            if elapsed < SEBON_CHECK_COOLDOWN_SECONDS:
                remaining = max(1, int(SEBON_CHECK_COOLDOWN_SECONDS - elapsed))
                return JSONResponse(
                    status_code=429,
                    content={
                        "message": f"Please wait {remaining}s before checking SEBON again.",
                        "cooldown_remaining_seconds": remaining,
                    },
                    headers={"Cache-Control": "no-store"},
                )

        result = await asyncio.to_thread(sync_sebon_category, clean_category, force=False)
        if result.get("synced_any"):
            await redis_cache.delete_by_prefix(f"nepse:sebon:v1:{clean_category}:")
            await redis_cache.delete_by_prefix("nepse:public-issues:v1:")
            await _refresh_edge_cache_and_snapshot(
                ["sebon", f"sebon-{clean_category}"],
                public_origin=_public_origin_from_request(request),
            )
        return JSONResponse(
            status_code=200,
            content=result,
            headers={"Cache-Control": "no-store"},
        )
    except Exception:
        logger.exception("Unexpected error during SEBON %s check-updates", clean_category)
        return JSONResponse(
            status_code=502,
            content={"message": "Could not check SEBON for updates right now."},
            headers={"Cache-Control": "no-store"},
        )


@app.post(
    "/api/sebon/{category}/public-issues/sync",
    dependencies=[Depends(verify_cron_secret)],
)
async def post_sebon_public_issues_sync(request: Request, category: str) -> JSONResponse:
    """Sync ShareSansar IPO/FPO opening dates into `sebon_public_issues`."""
    clean_category = category.strip().lower()
    if get_sebon_source_config(clean_category) is None:
        return JSONResponse(
            status_code=404,
            content={"message": f"Unknown SEBON category '{category}'."},
            headers={"Cache-Control": "no-store"},
        )
    try:
        result = await asyncio.to_thread(sync_public_issues, clean_category)
        if result.get("records_saved", 0) > 0:
            await redis_cache.delete_by_prefix("nepse:public-issues:v1:")
            await redis_cache.delete_by_prefix(f"nepse:sebon:v1:{clean_category}:approved:")
            await redis_cache.delete_by_prefix("nepse:calendar:v1:")
            await _refresh_edge_cache_and_snapshot(
                ["sebon", f"sebon-{clean_category}"],
                public_origin=_public_origin_from_request(request),
            )
        return JSONResponse(status_code=200, content=result, headers={"Cache-Control": "no-store"})
    except RuntimeError as exc:
        return JSONResponse(status_code=503, content={"message": str(exc)}, headers={"Cache-Control": "no-store"})
    except Exception:
        logger.exception("Failed syncing ShareSansar public issues for %s", clean_category)
        return JSONResponse(
            status_code=502,
            content={"message": "Could not sync public issues right now."},
            headers={"Cache-Control": "no-store"},
        )


@app.api_route(
    "/api/sebon/cron",
    methods=["GET", "POST"],
    dependencies=[Depends(verify_cron_secret)],
)
async def run_sebon_cron(
    request: Request,
    category: str = "ipo",
    force: bool = False,
) -> JSONResponse:
    """Scheduled check: fetch & extract SEBON PDFs only if published date or file changed."""
    clean_category = category.strip().lower()
    if get_sebon_source_config(clean_category) is None:
        return JSONResponse(
            status_code=404,
            content={"status": "failed", "message": f"Unknown SEBON category '{category}'."},
        )
    try:
        result = await asyncio.to_thread(
            sync_sebon_category,
            clean_category,
            force=force,
        )
        if result.get("synced_any"):
            await redis_cache.delete_by_prefix(f"nepse:sebon:v1:{clean_category}:")
            await redis_cache.delete_by_prefix("nepse:public-issues:v1:")
            await _refresh_edge_cache_and_snapshot(
                ["sebon", f"sebon-{clean_category}"],
                public_origin=_public_origin_from_request(request),
            )
        return JSONResponse(status_code=200, content=result)
    except RuntimeError as exc:
        return JSONResponse(
            status_code=503,
            content={"status": "failed", "message": str(exc)},
        )
    except Exception:
        logger.exception("Unexpected error during SEBON %s sync", clean_category)
        return JSONResponse(
            status_code=502,
            content={"status": "failed", "message": "SEBON sync failed."},
        )


FRONTEND_DIST_DIR = ROOT_DIR / "frontend" / "dist"
FRONTEND_INDEX = FRONTEND_DIST_DIR / "index.html"


@app.get("/home", include_in_schema=False)
@app.get("/announcements", include_in_schema=False)
@app.get("/calendar", include_in_schema=False)
@app.get("/sebon", include_in_schema=False)
@app.get("/sebon/{subpath:path}", include_in_schema=False)
@app.get("/approved/{symbol}", include_in_schema=False)
@app.get("/public-issues", include_in_schema=False)
@app.get("/public-issues/{symbol}", include_in_schema=False)
@app.get("/public-issues/{issue_type}/{symbol}", include_in_schema=False)
@app.get("/public-issue", include_in_schema=False)
@app.get("/dividends", include_in_schema=False)
@app.get("/latest-dividends", include_in_schema=False)
@app.get("/company/{symbol}", include_in_schema=False)
@app.get("/calculator", include_in_schema=False)
@app.get("/calculator/{subpath:path}", include_in_schema=False)
@app.get("/buysell", include_in_schema=False)
@app.get("/adjustment", include_in_schema=False)
@app.get("/dividend", include_in_schema=False)
@app.get("/averaging", include_in_schema=False)
def serve_frontend_page(request: Request, symbol: str | None = None) -> Response:
    """Serve the built React app for local deep links."""
    if not FRONTEND_INDEX.exists():
        raise HTTPException(
            status_code=503,
            detail="This page is temporarily unavailable.",
        )
    return FileResponse(
        FRONTEND_INDEX,
        headers={"Cache-Control": "no-cache, must-revalidate"},
    )


# Serve the built React app locally when available. During development, use Vite.
if FRONTEND_DIST_DIR.exists() and not os.environ.get("VERCEL"):
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIST_DIR), html=True), name="frontend")
