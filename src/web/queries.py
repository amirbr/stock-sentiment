"""Read-only queries that back the web dashboard.

The DB path is resolved per call via config.db_path() so tests can point at a
temporary database with the DB_PATH env var.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from .. import db
from ..config import db_path, load_watchlist

STALE_HOURS = 18  # collection runs ~twice a weekday; older than this is "stale"


def _topics(raw) -> list[str]:
    if not raw:
        return []
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return [raw]


def _display_name(symbol: str) -> str:
    """Human-friendly company name for a symbol (first watchlist alias)."""
    for t in load_watchlist().tickers:
        if t.symbol == symbol:
            return t.names[0] if t.names else symbol
    return symbol


def overview() -> list[dict]:
    """One row per watchlist ticker: latest daily_summary + latest close."""
    wl = load_watchlist()
    out: list[dict] = []
    with db.get_conn(db_path()) as conn:
        for symbol in wl.symbols():
            ds = conn.execute(
                "SELECT * FROM daily_summary WHERE symbol=? ORDER BY date DESC LIMIT 1",
                (symbol,),
            ).fetchone()
            px = conn.execute(
                "SELECT date, close FROM prices WHERE symbol=? ORDER BY date DESC LIMIT 2",
                (symbol,),
            ).fetchall()
            close = px[0]["close"] if px else None
            price_change = None
            if len(px) >= 2 and px[1]["close"]:
                price_change = (px[0]["close"] - px[1]["close"]) / px[1]["close"] * 100
            out.append({
                "symbol": symbol,
                "name": _display_name(symbol),
                "date": ds["date"] if ds else None,
                "weighted_sentiment": ds["weighted_sentiment"] if ds else None,
                "sentiment_change": ds["sentiment_change"] if ds else None,
                "top_topics": _topics(ds["top_topics"]) if ds else [],
                "n_items": ds["n_items"] if ds else 0,
                "n_unique_sources": ds["n_unique_sources"] if ds else 0,
                "close": close,
                "price_date": px[0]["date"] if px else None,
                "price_change": price_change,
            })
    return out


def sentiment_trend(symbol: str, limit: int = 30) -> dict:
    with db.get_conn(db_path()) as conn:
        rows = conn.execute(
            "SELECT date, weighted_sentiment FROM daily_summary WHERE symbol=? "
            "ORDER BY date ASC LIMIT ?",
            (symbol, limit),
        ).fetchall()
    return {"labels": [r["date"] for r in rows],
            "values": [r["weighted_sentiment"] for r in rows]}


def ticker_detail(symbol: str) -> dict:
    with db.get_conn(db_path()) as conn:
        ds = conn.execute(
            "SELECT * FROM daily_summary WHERE symbol=? ORDER BY date DESC LIMIT 1",
            (symbol,),
        ).fetchone()
        items = conn.execute(
            """
            SELECT i.title, i.body, i.url, i.source_id, a.sentiment, a.topic,
                   a.claim_type, a.bot_suspect
            FROM items i
            JOIN item_tickers it ON it.item_id = i.id AND it.symbol = ?
            JOIN analysis a ON a.item_id = i.id AND a.duplicate_of IS NULL
            -- titled items (news/articles) first, then most recent
            ORDER BY (i.title IS NULL OR i.title = '') ASC, i.id DESC
            LIMIT 25
            """,
            (symbol,),
        ).fetchall()
        claims = conn.execute(
            """
            SELECT claim_text, status, evidence FROM claims
            WHERE symbol=? AND status IN ('verified','contradicted','pending')
              -- skip junk "claims" that are just a cashtag / a few characters
              AND claim_text LIKE '% %' AND length(trim(claim_text)) >= 12
            ORDER BY CASE status WHEN 'contradicted' THEN 0 WHEN 'verified' THEN 1
                                 ELSE 2 END, id DESC
            LIMIT 20
            """,
            (symbol,),
        ).fetchall()
    return {
        "symbol": symbol,
        "name": _display_name(symbol),
        "summary_text": ds["summary_text"] if ds else None,
        "date": ds["date"] if ds else None,
        "weighted_sentiment": ds["weighted_sentiment"] if ds else None,
        "sentiment_change": ds["sentiment_change"] if ds else None,
        "top_topics": _topics(ds["top_topics"]) if ds else [],
        "news_items": [dict(r) for r in items],
        "claims": [dict(r) for r in claims],
        "trend": sentiment_trend(symbol),
    }


def source_health() -> list[dict]:
    """Latest status per source + error count over recent runs."""
    with db.get_conn(db_path()) as conn:
        rows = conn.execute(
            """
            SELECT sh.source_id, sh.run_at, sh.status, sh.items_found, sh.error
            FROM source_health sh
            JOIN (SELECT source_id, MAX(id) AS mx FROM source_health GROUP BY source_id) last
              ON last.mx = sh.id
            ORDER BY sh.source_id ASC
            """
        ).fetchall()
        errs = {r["source_id"]: r["n"] for r in conn.execute(
            "SELECT source_id, COUNT(*) n FROM source_health "
            "WHERE status NOT IN ('ok','skipped') GROUP BY source_id"
        ).fetchall()}
    return [{"source_id": r["source_id"], "run_at": r["run_at"], "status": r["status"],
             "items_found": r["items_found"], "error": r["error"],
             "error_count": errs.get(r["source_id"], 0)} for r in rows]


def freshness() -> dict:
    """Overall data freshness + any sources not currently healthy."""
    with db.get_conn(db_path()) as conn:
        last = conn.execute("SELECT MAX(fetched_at) AS m FROM items").fetchone()["m"]
        unhealthy = [r["source_id"] for r in source_health_rows(conn)
                     if r["status"] not in ("ok", "skipped")]
    hours = None
    stale = False
    if last:
        try:
            dt = datetime.fromisoformat(last)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            hours = (datetime.now(timezone.utc) - dt).total_seconds() / 3600
            stale = hours > STALE_HOURS
        except ValueError:
            pass
    else:
        stale = True
    return {"last_fetch": last, "hours_since": hours, "stale": stale,
            "unhealthy_sources": unhealthy}


def source_health_rows(conn):
    return conn.execute(
        """
        SELECT sh.source_id, sh.status FROM source_health sh
        JOIN (SELECT source_id, MAX(id) AS mx FROM source_health GROUP BY source_id) last
          ON last.mx = sh.id
        """
    ).fetchall()
