"""Phase 4 aggregation: per-ticker, per-day rollups into daily_summary.

weighted_sentiment = sum(w_i * sentiment_i) / sum(w_i), where
w_i = source_weight * confidence, and duplicate items are excluded (they are
filtered out in the SQL via analysis.duplicate_of IS NULL).

Days are bucketed by fetched_at date (reliable ISO), which is when we collected
the item. sentiment_change compares to the most recent prior day for the ticker.
"""
from __future__ import annotations

import json
import sqlite3
from collections import Counter
from dataclasses import dataclass
from datetime import date as _date

from .. import db
from ..config import Watchlist, db_path, load_watchlist


@dataclass
class DayAgg:
    symbol: str
    date: str
    n_items: int
    n_unique_sources: int
    weighted_sentiment: float
    sentiment_change: float | None
    top_topics: list[str]


def _weighted_sentiment(rows) -> float:
    num = 0.0
    den = 0.0
    for r in rows:
        w = (r["source_weight"] or 0.5) * (r["confidence"] if r["confidence"] is not None else 0.0)
        if w <= 0:
            continue
        num += w * (r["sentiment"] if r["sentiment"] is not None else 0.0)
        den += w
    return (num / den) if den else 0.0


def aggregate_symbol_day(conn: sqlite3.Connection, symbol: str, day: str) -> DayAgg | None:
    rows = db.analyzed_items_for_day(conn, symbol, day)
    if not rows:
        return None
    ws = round(_weighted_sentiment(rows), 4)
    topics = Counter(r["topic"] for r in rows if r["topic"])
    top_topics = [t for t, _ in topics.most_common(3)]
    n_sources = len({r["source_id"] for r in rows})

    prev = db.prev_daily_summary(conn, symbol, day)
    change = None
    if prev is not None and prev["weighted_sentiment"] is not None:
        change = round(ws - prev["weighted_sentiment"], 4)

    return DayAgg(symbol, day, len(rows), n_sources, ws, change, top_topics)


def store_day_agg(conn: sqlite3.Connection, agg: DayAgg, summary_text: str | None = None) -> None:
    db.upsert_daily_summary(conn, {
        "symbol": agg.symbol, "date": agg.date,
        "n_items": agg.n_items, "n_unique_sources": agg.n_unique_sources,
        "weighted_sentiment": agg.weighted_sentiment,
        "sentiment_change": agg.sentiment_change,
        "top_topics": json.dumps(agg.top_topics),
        "summary_text": summary_text,
    })


def aggregate_day(day: str | None = None, watchlist: Watchlist | None = None,
                  path: str | None = None) -> list[DayAgg]:
    """Aggregate every watchlist symbol for `day` (default: today UTC)."""
    watchlist = watchlist or load_watchlist()
    path = path or db_path()
    day = day or _date.today().isoformat()
    db.init_db(path)
    results: list[DayAgg] = []
    with db.get_conn(path) as conn:
        for symbol in watchlist.symbols():
            agg = aggregate_symbol_day(conn, symbol, day)
            if agg is None:
                continue
            store_day_agg(conn, agg)
            results.append(agg)
    return results
