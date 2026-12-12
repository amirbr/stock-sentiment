"""FastAPI dashboard (Phase 5).

Run locally:
    uvicorn src.web.app:app --reload

Read-only views over the SQLite data: home (one card per ticker), ticker detail
(key items, claims, daily summary, trend), and source health. A banner warns when
data is stale or a source is down. Every page carries the "Not investment advice"
footer.
"""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from . import queries

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

app = FastAPI(title="Stock Sentiment & Verification")


def _ctx(**kw) -> dict:
    base = {"freshness": queries.freshness()}
    base.update(kw)
    return base


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return TEMPLATES.TemplateResponse(request, "index.html",
                                      _ctx(tickers=queries.overview()))


@app.get("/ticker/{symbol}", response_class=HTMLResponse)
def ticker(request: Request, symbol: str):
    return TEMPLATES.TemplateResponse(request, "ticker.html",
                                      _ctx(d=queries.ticker_detail(symbol.upper())))


@app.get("/health", response_class=HTMLResponse)
def health(request: Request):
    return TEMPLATES.TemplateResponse(request, "health.html",
                                      _ctx(sources=queries.source_health()))
