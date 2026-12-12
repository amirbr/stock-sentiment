"""Price collector using yfinance.

Unlike the text collectors this writes to the `prices` table rather than
`items`, so it overrides run(). On failure it keeps the last known data
(prices are upserted, never deleted) and records the error to source_health.
"""
from __future__ import annotations

import sqlite3

from ..config import Source, Watchlist, load_watchlist
from .. import db
from .base import Collector, HttpClient, TickerTagger, utc_now_iso


class PriceCollector(Collector):
    def __init__(self, source: Source, settings, http: HttpClient, tagger: TickerTagger,
                 watchlist: Watchlist | None = None):
        super().__init__(source, settings, http, tagger)
        self._watchlist = watchlist or load_watchlist()

    def collect(self):  # not used; prices override run()
        return []

    def run(self, conn: sqlite3.Connection) -> dict:
        import yfinance as yf  # imported lazily so Phase-1 import is cheap

        run_at = utc_now_iso()
        status = "ok"
        error: str | None = None
        rows_written = 0
        lookback = self.settings.prices.lookback_days
        symbols = self._watchlist.symbols()

        try:
            data = yf.download(
                tickers=" ".join(symbols),
                period=f"{max(lookback, 5)}d",
                interval="1d",
                group_by="ticker",
                auto_adjust=False,
                progress=False,
                threads=False,
            )
            for symbol in symbols:
                try:
                    sub = data[symbol] if len(symbols) > 1 else data
                except (KeyError, TypeError):
                    continue
                for date, r in sub.dropna(how="all").iterrows():
                    db.upsert_price(
                        conn,
                        {
                            "symbol": symbol,
                            "date": str(date.date()),
                            "open": _f(r.get("Open")),
                            "high": _f(r.get("High")),
                            "low": _f(r.get("Low")),
                            "close": _f(r.get("Close")),
                            "volume": _f(r.get("Volume")),
                        },
                    )
                    rows_written += 1
        except Exception as exc:  # noqa: BLE001
            status = "error"
            error = f"{type(exc).__name__}: {exc}"

        db.record_source_health(conn, self.source.id, run_at, status, rows_written, error)
        return {
            "source_id": self.source.id,
            "status": status,
            "found": rows_written,
            "stored": rows_written,
            "error": error,
        }


def _f(val):
    try:
        if val is None:
            return None
        return float(val)
    except (TypeError, ValueError):
        return None
