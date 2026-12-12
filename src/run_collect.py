"""Entry point for a single collection run (used by the scheduler).

    python -m src.run_collect

Iterates every enabled source, runs its collector with full error isolation,
stores raw items + prices, tags tickers, and records per-source health.
One failing source never stops the others.
"""
from __future__ import annotations

import sys

from . import db
from .config import Source, db_path, load_settings, load_sources, load_watchlist
from .collectors.base import Collector, HttpClient, TickerTagger
from .collectors.rss import RssCollector
from .collectors.reddit import RedditCollector
from .collectors.sec_edgar import SecEdgarCollector
from .collectors.prices import PriceCollector
from .collectors.web_page import WebPageCollector
from .collectors.stocktwits import StockTwitsCollector
from .collectors.hacker_news import HackerNewsCollector

COLLECTOR_TYPES: dict[str, type[Collector]] = {
    "rss": RssCollector,
    "reddit": RedditCollector,
    "sec": SecEdgarCollector,
    "price": PriceCollector,
    "web_page": WebPageCollector,
    "stocktwits": StockTwitsCollector,
    "hackernews": HackerNewsCollector,
}


def build_collector(source: Source, settings, http, tagger) -> Collector | None:
    cls = COLLECTOR_TYPES.get(source.type)
    if cls is None:
        return None
    return cls(source, settings, http, tagger)


def run_once() -> list[dict]:
    settings = load_settings()
    sources = load_sources()
    watchlist = load_watchlist()
    path = db_path()

    db.init_db(path)
    results: list[dict] = []
    tagger = TickerTagger(watchlist)

    with db.get_conn(path) as conn, HttpClient(settings) as http:
        # Keep the sources table in sync with the config.
        for source in sources.sources:
            db.upsert_source(conn, source.model_dump())

        for source in sources.enabled():
            collector = build_collector(source, settings, http, tagger)
            if collector is None:
                db.record_source_health(
                    conn, source.id, _now(), "error", 0,
                    f"unknown source type: {source.type}",
                )
                results.append({"source_id": source.id, "status": "error",
                                "found": 0, "stored": 0,
                                "error": f"unknown type {source.type}"})
                continue
            result = collector.run(conn)
            conn.commit()  # persist each source as it finishes
            results.append(result)

    return results


def _now() -> str:
    from .collectors.base import utc_now_iso
    return utc_now_iso()


def _print_report(results: list[dict]) -> None:
    print(f"\n{'SOURCE':<20} {'STATUS':<16} {'FOUND':>6} {'STORED':>7}  ERROR")
    print("-" * 72)
    for r in results:
        err = (r.get("error") or "")[:28]
        print(f"{r['source_id']:<20} {r['status']:<16} {r['found']:>6} "
              f"{r['stored']:>7}  {err}")
    total_stored = sum(r["stored"] for r in results)
    print("-" * 72)
    print(f"Total new items/rows stored this run: {total_stored}\n")


def main() -> int:
    results = run_once()
    _print_report(results)
    return 0


if __name__ == "__main__":
    sys.exit(main())
