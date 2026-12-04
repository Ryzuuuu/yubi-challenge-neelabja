"""HTTP API (FastAPI) and the single-page UI.

The API is a thin shell: it parses JSON, calls the same functions the CLI and pipeline
use, and maps engine errors to HTTP 422 with every validation problem listed. It holds
no state between requests, so it scales horizontally behind a load balancer.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .batch import compile_book, yield_batch
from .errors import BondEngineError, ValidationError
from .io import to_jsonable
from .pricing import BondContext, build_context, price_from_yield, risk_metrics, yield_from_price
from .schedule import build_schedule, settlement_date
from .termsheet import termsheet_from_dict

MAX_BATCH = 10_000
STATIC = Path(__file__).resolve().parent / "static"

app = FastAPI(title="Bond Pricing Engine", version=__version__,
              description="Deterministic bond pricing with Indian market conventions.")
app.mount("/static", StaticFiles(directory=STATIC), name="static")  # style.css, app.js


class ScheduleRequest(BaseModel):
    termsheet: dict[str, Any]


class PriceRequest(BaseModel):
    termsheet: dict[str, Any]
    settlement_date: date | None = Field(
        None, description="Settlement date; defaults to trade_date + the bond's T+n lag")
    trade_date: date | None = None
    yield_: float | None = Field(None, alias="yield", description="Decimal, 0.0712 = 7.12%")
    clean_price: float | None = Field(None, description="Per 100 of outstanding face")


class BatchItem(BaseModel):
    termsheet: dict[str, Any]
    settlement_date: date
    clean_price: float


class BatchRequest(BaseModel):
    items: list[BatchItem]


@app.exception_handler(BondEngineError)
async def engine_error(_: Request, exc: BondEngineError) -> JSONResponse:
    problems = exc.problems if isinstance(exc, ValidationError) else [str(exc)]
    return JSONResponse(status_code=422, content={"error": type(exc).__name__,
                                                  "problems": problems})


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "version": __version__}


@app.post("/v1/schedule")
def schedule(req: ScheduleRequest) -> Any:
    sched = build_schedule(termsheet_from_dict(req.termsheet))
    return to_jsonable({"id": sched.termsheet.id, "flows": list(sched.flows)})


def _context(raw: dict[str, Any], settle: date | None, trade: date | None) -> BondContext:
    ts = termsheet_from_dict(raw)
    if settle is None:
        if trade is None:
            raise ValidationError("give settlement_date or trade_date")
        settle = settlement_date(ts, trade)
    return build_context(build_schedule(ts), settle)


@app.post("/v1/price")
def price(req: PriceRequest) -> Any:
    if (req.yield_ is None) == (req.clean_price is None):
        raise ValidationError("give exactly one of yield or clean_price")
    ctx = _context(req.termsheet, req.settlement_date, req.trade_date)
    y = req.yield_ if req.yield_ is not None else yield_from_price(ctx, req.clean_price or 0.0)
    res = price_from_yield(ctx, y)
    sched = build_schedule(ctx.termsheet)
    return to_jsonable({
        "id": ctx.termsheet.id, "settlement_date": ctx.settle, "yield": y,
        "clean": res.clean, "dirty": res.dirty, "accrued": res.accrued,
        "accrued_interest": ctx.accrued, "risk": risk_metrics(ctx, y),
        "settlement_amount_per_bond": res.settlement_amount(ctx),
        "conventions": {"day_count": ctx.termsheet.day_count,
                        "yield_convention": ctx.termsheet.yield_convention,
                        "calendar": ctx.termsheet.calendar},
        "flows": list(sched.flows), "first_buyer_flow": ctx.next_index,
    })


@app.post("/v1/batch/yields")
def batch_yields(req: BatchRequest) -> Any:
    if not req.items:
        raise ValidationError("items must not be empty")
    if len(req.items) > MAX_BATCH:
        raise ValidationError(f"at most {MAX_BATCH} items per request")
    contexts = [build_context(build_schedule(termsheet_from_dict(it.termsheet)),
                              it.settlement_date) for it in req.items]
    res = yield_batch(compile_book(contexts), np.array([it.clean_price for it in req.items]))
    return {"yields": [None if np.isnan(y) else float(y) for y in res.yields],
            "iterations": res.iterations}


@app.get("/", response_class=HTMLResponse)
def ui() -> str:
    return (STATIC / "index.html").read_text(encoding="utf-8")
