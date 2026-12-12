"""StockTwits collector (public JSON API, no account needed for reads).

Fetches the recent message stream for each watchlist symbol from
https://api.stocktwits.com/api/2/streams/symbol/{symbol}.json and stores each
message as an item. StockTwits exposes an author-declared Bullish/Bearish label
per message; we keep the raw body here (Phase 2 re-derives sentiment), but the
native label is available for a future enhancement — see README open questions.
"""
from __future__ import annotations

from datetime import datetime, timezone

from ..config import Source, Watchlist, load_watchlist
from .base import Collector, HttpClient, Item, TickerTagger


class StockTwitsCollector(Collector):
    def __init__(self, source: Source, settings, http: HttpClient, tagger: TickerTagger,
                 watchlist: Watchlist | None = None):
        super().__init__(source, settings, http, tagger)
        self._watchlist = watchlist or load_watchlist()

    def collect(self) -> list[Item]:
        template = self.source.url_template
        if not template:
            return []
        items: list[Item] = []
        for t in self._watchlist.tickers:
            url = template.format(symbol=t.symbol)
            # StockTwits is a public JSON API, not a crawled web page.
            resp = self.http.get(url, check_robots=False)
            data = resp.json()
            for m in data.get("messages", [])[: self.source.limit]:
                ext_id = str(m.get("id"))
                user = (m.get("user") or {}).get("username")
                sentiment = ((m.get("entities") or {}).get("sentiment") or {})
                label = sentiment.get("basic") if isinstance(sentiment, dict) else None
                items.append(
                    Item(
                        source_id=self.source.id,
                        external_id=ext_id,
                        url=f"https://stocktwits.com/{user}/message/{ext_id}" if user else None,
                        author=user,
                        title=None,
                        body=m.get("body"),
                        published_at=_norm_time(m.get("created_at")),
                        source_sentiment=label,  # "Bullish" | "Bearish" | None
                    )
                )
        return items


def _norm_time(created_at: str | None) -> str | None:
    if not created_at:
        return None
    try:
        dt = datetime.strptime(created_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        return dt.isoformat()
    except (ValueError, TypeError):
        return created_at
