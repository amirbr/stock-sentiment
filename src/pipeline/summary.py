"""Phase 4 daily written summary.

Produces a short, plain-language summary per ticker/day that ALWAYS cites source
links and never gives advice or forecasts. The narrative is written by the
configured (stronger) provider; source links are appended deterministically so
citations are guaranteed even if the model omits them. If no provider is
available (e.g. no Anthropic key), a factual template is used instead.
"""
from __future__ import annotations

import sqlite3

from .. import db
from .aggregate import DayAgg

DISCLAIMER = "Information only. Not investment advice."


def select_key_items(rows, n: int = 6) -> list[sqlite3.Row]:
    """Most salient items: strongest weighted sentiment, with a usable link."""
    scored = sorted(
        rows,
        key=lambda r: abs((r["sentiment"] or 0.0)) * (r["source_weight"] or 0.5),
        reverse=True,
    )
    return [r for r in scored if r["url"]][:n]


def render_sources(key_items) -> str:
    lines = ["Sources:"]
    for i, r in enumerate(key_items, 1):
        title = (r["title"] or "").strip() or "(untitled)"
        lines.append(f"[{i}] {title} — {r['url']}")
    return "\n".join(lines)


def build_prompt(symbol: str, agg: DayAgg, key_items) -> str:
    change = "n/a" if agg.sentiment_change is None else f"{agg.sentiment_change:+.2f}"
    listing = "\n".join(
        f"[{i}] (sentiment {r['sentiment']:+.2f}, {r['topic']}) {(r['title'] or '').strip()}"
        for i, r in enumerate(key_items, 1)
    )
    return (
        f"Write a concise, neutral daily summary (<=120 words) of what sources are "
        f"saying about {symbol} today. Report the mood, main topics, and any "
        f"disagreement between sources. Do NOT give investment advice, price "
        f"targets, or predictions. Refer to items by their [number].\n\n"
        f"Weighted sentiment: {agg.weighted_sentiment:+.2f} (change vs prior day: {change}). "
        f"Items: {agg.n_items} from {agg.n_unique_sources} sources. "
        f"Top topics: {', '.join(agg.top_topics) or 'n/a'}.\n\n"
        f"Items:\n{listing}"
    )


def _fallback_narrative(symbol: str, agg: DayAgg) -> str:
    change = "" if agg.sentiment_change is None else f", changed {agg.sentiment_change:+.2f} vs the prior day"
    mood = ("positive" if agg.weighted_sentiment > 0.15 else
            "negative" if agg.weighted_sentiment < -0.15 else "mixed/neutral")
    topics = ", ".join(agg.top_topics) or "various topics"
    return (
        f"{symbol}: coverage today was {mood} (weighted sentiment "
        f"{agg.weighted_sentiment:+.2f}{change}), across {agg.n_items} items from "
        f"{agg.n_unique_sources} sources. Main topics: {topics}."
    )


def write_summary(provider, symbol: str, agg: DayAgg, rows) -> str:
    key_items = select_key_items(rows)
    narrative = None
    if provider is not None:
        try:
            narrative = provider.summarize(build_prompt(symbol, agg, key_items)).data.get("text")
        except Exception:
            narrative = None
    if not narrative:
        narrative = _fallback_narrative(symbol, agg)
    sources = render_sources(key_items)
    return f"{narrative.strip()}\n\n{sources}\n\n{DISCLAIMER}"


def generate_summaries(provider, day: str, watchlist, path: str | None = None) -> dict:
    """Aggregate must have run for `day` first. Writes summary_text per symbol."""
    path = path or db_path_default()
    results = {}
    with db.get_conn(path) as conn:
        for symbol in watchlist.symbols():
            agg_row = conn.execute(
                "SELECT * FROM daily_summary WHERE symbol=? AND date=?", (symbol, day)
            ).fetchone()
            if agg_row is None:
                continue
            rows = db.analyzed_items_for_day(conn, symbol, day)
            agg = DayAgg(symbol, day, agg_row["n_items"], agg_row["n_unique_sources"],
                         agg_row["weighted_sentiment"], agg_row["sentiment_change"],
                         _parse_topics(agg_row["top_topics"]))
            text = write_summary(provider, symbol, agg, rows)
            conn.execute("UPDATE daily_summary SET summary_text=? WHERE symbol=? AND date=?",
                         (text, symbol, day))
            results[symbol] = text
    return results


def _parse_topics(raw) -> list[str]:
    import json
    if not raw:
        return []
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return [raw]


def db_path_default() -> str:
    from ..config import db_path
    return db_path()
