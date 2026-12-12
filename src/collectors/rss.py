"""RSS/Atom collector built on feedparser.

Supports two shapes of source:
  * fixed url            -> fetch one feed
  * url_template + per_ticker -> expand {symbol}/{query} once per watchlist ticker
"""
from __future__ import annotations

from urllib.parse import quote_plus

import feedparser

from ..config import Source, Watchlist, load_watchlist
from .base import Collector, HttpClient, Item, SourceBlocked, TickerTagger


def _entry_external_id(source_id: str, entry) -> str:
    # Prefer a stable guid/id; fall back to the link, then the title.
    for key in ("id", "guid", "link", "title"):
        val = entry.get(key)
        if val:
            return str(val)
    return f"{source_id}:{hash(str(entry))}"


def _entry_published(entry) -> str | None:
    for key in ("published", "updated", "created"):
        val = entry.get(key)
        if val:
            return str(val)
    return None


def _entry_body(entry) -> str | None:
    if entry.get("summary"):
        return str(entry["summary"])
    content = entry.get("content")
    if content and isinstance(content, list) and content:
        return str(content[0].get("value", "")) or None
    return None


class RssCollector(Collector):
    def __init__(self, source: Source, settings, http: HttpClient, tagger: TickerTagger,
                 watchlist: Watchlist | None = None):
        super().__init__(source, settings, http, tagger)
        self._watchlist = watchlist or load_watchlist()

    def _urls(self) -> list[str]:
        if self.source.per_ticker and self.source.url_template:
            urls = []
            for t in self._watchlist.tickers:
                query = quote_plus(" OR ".join([t.symbol] + t.names))
                urls.append(
                    self.source.url_template.format(symbol=t.symbol, query=query)
                )
            return urls
        if self.source.url:
            return [self.source.url]
        return []

    def collect(self) -> list[Item]:
        items: list[Item] = []
        seen: set[str] = set()
        for url in self._urls():
            resp = self.http.get(url)  # raises SourceBlocked on 403/429
            parsed = feedparser.parse(resp.content)
            for entry in parsed.entries:
                ext_id = _entry_external_id(self.source.id, entry)
                if ext_id in seen:
                    continue
                seen.add(ext_id)
                items.append(
                    Item(
                        source_id=self.source.id,
                        external_id=ext_id,
                        url=entry.get("link"),
                        author=entry.get("author"),
                        title=entry.get("title"),
                        body=_entry_body(entry),
                        published_at=_entry_published(entry),
                    )
                )
        return items
