"""Hacker News collector via the free Algolia search API (no account needed).

Searches recent stories per watchlist ticker using the ticker's primary name
(e.g. "Nvidia") and stores each matching story as an item. Good signal for
tech-community attention around a company.
"""
from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import quote_plus

from ..config import Source, Watchlist, load_watchlist
from .base import Collector, HttpClient, Item, TickerTagger


class HackerNewsCollector(Collector):
    def __init__(self, source: Source, settings, http: HttpClient, tagger: TickerTagger,
                 watchlist: Watchlist | None = None):
        super().__init__(source, settings, http, tagger)
        self._watchlist = watchlist or load_watchlist()

    def collect(self) -> list[Item]:
        template = self.source.url_template
        if not template:
            return []
        items: list[Item] = []
        seen: set[str] = set()
        for t in self._watchlist.tickers:
            term = t.names[0] if t.names else t.symbol
            url = template.format(query=quote_plus(term), symbol=t.symbol)
            resp = self.http.get(url, check_robots=False)  # public JSON API
            data = resp.json()
            for h in data.get("hits", [])[: self.source.limit]:
                ext_id = str(h.get("objectID"))
                if ext_id in seen:
                    continue
                seen.add(ext_id)
                title = h.get("title") or h.get("story_title")
                body = h.get("story_text") or ""
                # Keep only hits that actually mention something on the watchlist.
                if not self.tagger.tags(title, body):
                    continue
                items.append(
                    Item(
                        source_id=self.source.id,
                        external_id=ext_id,
                        url=h.get("url") or f"https://news.ycombinator.com/item?id={ext_id}",
                        author=h.get("author"),
                        title=title,
                        body=body,
                        published_at=_norm_time(h.get("created_at_i")),
                    )
                )
        return items


def _norm_time(created_at_i) -> str | None:
    if not created_at_i:
        return None
    try:
        return datetime.fromtimestamp(int(created_at_i), timezone.utc).isoformat()
    except (ValueError, TypeError, OSError):
        return None
