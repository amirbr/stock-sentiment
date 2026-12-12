"""Trafilatura-based fallback collector for pages with no feed or API.

Fetches a single page and extracts the main article text. Used sparingly and
only where no RSS/API exists. Extraction failures are handled gracefully
(the item is skipped, not fatal).
"""
from __future__ import annotations

import trafilatura

from ..config import Source
from .base import Collector, HttpClient, Item, TickerTagger


class WebPageCollector(Collector):
    def collect(self) -> list[Item]:
        if not self.source.url:
            return []
        resp = self.http.get(self.source.url)  # robots-checked, rate-limited
        extracted = trafilatura.extract(resp.text) or ""
        if not extracted.strip():
            return []  # extraction failed gracefully
        title = None
        meta = trafilatura.extract_metadata(resp.text)
        if meta is not None:
            title = meta.title
        return [
            Item(
                source_id=self.source.id,
                external_id=self.source.url,
                url=self.source.url,
                title=title or self.source.url,
                body=extracted,
            )
        ]
