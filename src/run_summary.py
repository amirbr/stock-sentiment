"""Entry point for Phase 4 aggregation + daily summaries.

    python -m src.run_summary [YYYY-MM-DD]

Aggregates per-ticker rollups for the day, writes a cited daily summary with the
configured summary provider (falls back to a factual template if unavailable),
and prints any alerts.
"""
from __future__ import annotations

import sys
from datetime import date

from . import db
from .config import db_path, load_settings, load_watchlist
from .pipeline.aggregate import aggregate_day
from .pipeline.summary import generate_summaries
from .pipeline.alerts import detect_alerts


def _provider(settings):
    name = (settings.llm or {}).get("summary_provider", "anthropic")
    try:
        from .llm.anthropic_provider import get_provider
        return get_provider(name, settings.llm)
    except Exception as exc:  # e.g. no API key -> template fallback
        print(f"(summary provider '{name}' unavailable: {exc}; using factual template)")
        return None


def main() -> int:
    day = sys.argv[1] if len(sys.argv) > 1 else date.today().isoformat()
    settings = load_settings()
    watchlist = load_watchlist()
    path = db_path()

    aggs = aggregate_day(day, watchlist, path)
    print(f"\naggregated {len(aggs)} ticker-days for {day}:")
    for a in aggs:
        chg = "n/a" if a.sentiment_change is None else f"{a.sentiment_change:+.2f}"
        print(f"  {a.symbol:<6} sent={a.weighted_sentiment:+.2f} (Δ {chg}) "
              f"items={a.n_items} sources={a.n_unique_sources} topics={a.top_topics}")

    provider = _provider(settings)
    summaries = generate_summaries(provider, day, watchlist, path)
    print(f"\nwrote {len(summaries)} summaries.")

    with db.get_conn(path) as conn:
        alerts = detect_alerts(conn, day, today=date.today().isoformat())
    if alerts:
        print("\nalerts:")
        for al in alerts:
            print(f"  [{al.kind}] {al.message}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
