"""Cheap relevance prefilter.

Items are already tagged to watchlist tickers at collection time (item_tickers),
so the prefilter simply selects tagged items that have not been analyzed yet.
This keeps expensive LLM calls off irrelevant items. A standalone matcher is
also exposed for testing and for sources that arrive untagged.
"""
from __future__ import annotations

import sqlite3

from ..config import Watchlist, load_watchlist
from .. import db


def is_relevant(title: str | None, body: str | None, watchlist: Watchlist | None = None) -> bool:
    wl = watchlist or load_watchlist()
    blob = " ".join(t for t in (title, body) if t).lower()
    for t in wl.tickers:
        if any(term in blob for term in t.match_terms()):
            return True
    return False


def candidate_items(conn: sqlite3.Connection, limit: int) -> list[sqlite3.Row]:
    return db.select_unanalyzed_items(conn, limit)
