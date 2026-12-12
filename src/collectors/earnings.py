"""Fetch earnings dates + EPS estimate/actual per watchlist ticker (yfinance).

Populates earnings_results (used to verify beat/miss claims) and
earnings_calendar (upcoming dates for alerts). Failures are isolated per ticker.
"""
from __future__ import annotations

import math
import sqlite3

from ..config import Watchlist, load_watchlist
from .. import db


def _num(v):
    try:
        f = float(v)
        return None if math.isnan(f) else f
    except (TypeError, ValueError):
        return None


def fetch_earnings(conn: sqlite3.Connection, watchlist: Watchlist | None = None,
                   limit_per_ticker: int = 12) -> dict:
    import yfinance as yf

    wl = watchlist or load_watchlist()
    stored = 0
    errors: dict[str, str] = {}
    for symbol in wl.symbols():
        try:
            df = yf.Ticker(symbol).get_earnings_dates(limit=limit_per_ticker)
            if df is None or df.empty:
                continue
            for ts, r in df.iterrows():
                date = str(ts.date())
                eps_est = _num(r.get("EPS Estimate"))
                eps_act = _num(r.get("Reported EPS"))
                surprise = _num(r.get("Surprise(%)"))
                db.upsert_earnings_result(conn, {
                    "symbol": symbol, "date": date, "period": None,
                    "eps_estimate": eps_est, "eps_actual": eps_act,
                    "surprise_pct": surprise,
                })
                # Record upcoming earnings dates (no actual yet) in the calendar.
                if eps_act is None:
                    conn.execute(
                        "INSERT OR IGNORE INTO earnings_calendar (symbol, date, time_of_day) "
                        "VALUES (?, ?, ?)",
                        (symbol, date, None),
                    )
                stored += 1
        except Exception as exc:  # noqa: BLE001 - isolate per ticker
            errors[symbol] = f"{type(exc).__name__}: {exc}"
    return {"stored": stored, "errors": errors}
