"""FastAPI application entrypoint for NEPSE Toolkit (Vercel + local dev)."""

from __future__ import annotations

import hmac
import os
import sys
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from api.db import load_local_env_defaults  # noqa: E402

load_local_env_defaults()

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
    ReloadCooldownError,
)

app = FastAPI(
    title="NEPSE Toolkit API",
    description="NEPSE Buy/Sell, Price Adjustment, Dividend, Share Averaging (WACC), and Latest Dividends API.",
    version="1.2.0",
)

dividend_service = DividendService()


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


def verify_cron_secret(authorization: str | None = Header(default=None)) -> None:
    """Protect scheduled update endpoint so visitors cannot trigger it."""
    secret = os.environ.get("CRON_SECRET", "").strip()
    if not secret:
        raise HTTPException(
            status_code=503,
            detail="CRON_SECRET is not configured on the server.",
        )
    expected = f"Bearer {secret}"
    if not authorization or not hmac.compare_digest(authorization, expected):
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


@app.get("/api/dividends")
async def get_saved_dividends() -> JSONResponse:
    """Return latest saved dividends from Neon."""
    try:
        data = await dividend_service.get_saved_dividends()
        return JSONResponse(status_code=200, content=data, headers={"Cache-Control": "no-store"})
    except DatabaseUnavailableError as exc:
        return JSONResponse(status_code=503, content={"message": str(exc)})


@app.post("/api/dividends/reload")
async def post_reload_dividends(
    payload: ReloadDividendsRequest | None = None,
) -> JSONResponse:
    """Reload live NEPSE announcements (or one symbol) with cooldown and save merged results."""
    symbol = payload.symbol if payload else None
    try:
        data = await dividend_service.reload_live(symbol=symbol)
        return JSONResponse(status_code=200, content=data, headers={"Cache-Control": "no-store"})
    except DatabaseUnavailableError as exc:
        return JSONResponse(status_code=503, content={"message": str(exc)})
    except ReloadCooldownError as exc:
        return JSONResponse(
            status_code=429,
            content={
                "message": str(exc),
                "cooldown_remaining_seconds": exc.remaining_seconds,
            },
        )
    except ValueError as exc:
        return JSONResponse(status_code=404, content={"message": str(exc)})
    except Exception:
        return JSONResponse(
            status_code=502,
            content={
                "message": "Could not reach NEPSE right now. Showing last saved list.",
            },
        )


@app.api_route(
    "/api/dividends/cron",
    methods=["GET", "POST"],
    dependencies=[Depends(verify_cron_secret)],
)
async def run_dividends_cron() -> JSONResponse:
    """Scheduled update: fetch latest NEPSE disclosures and persist them in Neon."""
    try:
        result = await dividend_service.run_scheduled_update()
        return JSONResponse(status_code=200, content=result)
    except DatabaseUnavailableError as exc:
        return JSONResponse(
            status_code=503,
            content={"status": "failed", "message": str(exc)},
        )
    except Exception as exc:
        return JSONResponse(
            status_code=502,
            content={
                "status": "failed",
                "message": f"NEPSE scheduled update failed; preserved existing list. ({exc})",
            },
        )


FRONTEND_DIST_DIR = ROOT_DIR / "frontend" / "dist"
FRONTEND_INDEX = FRONTEND_DIST_DIR / "index.html"


@app.get("/home", include_in_schema=False)
@app.get("/announcements", include_in_schema=False)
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
            detail="Frontend build is missing. Run `npm --prefix frontend run build` or use the Vite dev server.",
        )
    return FileResponse(
        FRONTEND_INDEX,
        headers={"Cache-Control": "no-cache, must-revalidate"},
    )


# Serve the built React app locally when available. During development, use Vite.
if FRONTEND_DIST_DIR.exists() and not os.environ.get("VERCEL"):
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIST_DIR), html=True), name="frontend")
