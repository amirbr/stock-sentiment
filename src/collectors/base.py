"""Collector interface and shared infrastructure.

Responsibilities handled here so individual collectors stay small:
  * HTTP with timeout, retries, exponential backoff, and per-host rate limiting
  * robots.txt checking (no circumvention: if disallowed, we skip + log)
  * a clear, descriptive User-Agent
  * turning raw source items into normalized `Item`s with a content hash
  * ticker tagging via the watchlist
  * a run() wrapper that stores items, dedupes, and records source_health so
    that one failing source never aborts the others.
"""
from __future__ import annotations

import hashlib
import sqlite3
import time
import urllib.robotparser
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlsplit

import httpx

from ..config import Settings, Source, Watchlist
from .. import db


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def compute_content_hash(title: str | None, body: str | None) -> str:
    """Stable hash of normalized text, used for near-duplicate detection."""
    norm = " ".join(((title or "") + " " + (body or "")).split()).lower()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


@dataclass
class Item:
    source_id: str
    external_id: str
    url: Optional[str] = None
    author: Optional[str] = None
    title: Optional[str] = None
    body: Optional[str] = None
    published_at: Optional[str] = None
    fetched_at: str = field(default_factory=utc_now_iso)
    content_hash: Optional[str] = None
    source_sentiment: Optional[str] = None  # source-declared label (e.g. StockTwits)

    def finalize(self) -> "Item":
        if not self.content_hash:
            self.content_hash = compute_content_hash(self.title, self.body)
        return self

    def as_row(self) -> dict:
        return {
            "source_id": self.source_id,
            "external_id": self.external_id,
            "url": self.url,
            "author": self.author,
            "title": self.title,
            "body": self.body,
            "published_at": self.published_at,
            "fetched_at": self.fetched_at,
            "content_hash": self.content_hash,
            "source_sentiment": self.source_sentiment,
        }


class SourceBlocked(Exception):
    """Raised when a source blocks us (429/403 or robots-disallowed)."""


class SourceSkipped(Exception):
    """Raised when a source is intentionally skipped (e.g. missing credentials)."""


class HttpClient:
    """httpx wrapper with retries, exponential backoff, per-host rate limiting,
    and robots.txt enforcement. Deliberately simple and transparent — no proxy
    rotation, no user-agent disguising."""

    def __init__(self, settings: Settings):
        self.s = settings.http
        self._last_request_at: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser] = {}
        self._client = httpx.Client(
            timeout=self.s.timeout_seconds,
            headers={"User-Agent": self.s.user_agent},
            follow_redirects=True,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "HttpClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _rate_limit(self, host: str) -> None:
        wait = self.s.rate_limit_per_host_seconds
        last = self._last_request_at.get(host)
        if last is not None:
            elapsed = time.monotonic() - last
            if elapsed < wait:
                time.sleep(wait - elapsed)
        self._last_request_at[host] = time.monotonic()

    def _robots_allows(self, url: str) -> bool:
        parts = urlsplit(url)
        host = f"{parts.scheme}://{parts.netloc}"
        rp = self._robots.get(host)
        if rp is None:
            rp = urllib.robotparser.RobotFileParser()
            rp.set_url(f"{host}/robots.txt")
            try:
                # Fetch robots.txt via httpx so our User-Agent/timeout apply.
                resp = self._client.get(f"{host}/robots.txt")
                if resp.status_code == 200:
                    rp.parse(resp.text.splitlines())
                else:
                    rp.parse([])  # no robots.txt -> allow by default
            except httpx.HTTPError:
                rp.parse([])  # unreachable robots.txt -> do not block collection
            self._robots[host] = rp
        return rp.can_fetch(self.s.user_agent, url)

    def get(self, url: str, *, check_robots: bool = True) -> httpx.Response:
        parts = urlsplit(url)
        host = parts.netloc

        if check_robots and not self._robots_allows(url):
            raise SourceBlocked(f"robots.txt disallows fetching {url}")

        last_exc: Exception | None = None
        for attempt in range(self.s.max_retries):
            self._rate_limit(host)
            try:
                resp = self._client.get(url)
            except httpx.HTTPError as exc:
                last_exc = exc
                time.sleep(self.s.backoff_base_seconds * (2 ** attempt))
                continue

            if resp.status_code in (403, 429):
                # Blocked. Back off; do not circumvent.
                raise SourceBlocked(f"{resp.status_code} from {host}")
            if resp.status_code >= 500:
                last_exc = httpx.HTTPStatusError(
                    f"{resp.status_code}", request=resp.request, response=resp
                )
                time.sleep(self.s.backoff_base_seconds * (2 ** attempt))
                continue

            resp.raise_for_status()
            return resp

        raise last_exc or httpx.HTTPError(f"failed to GET {url}")


class TickerTagger:
    """Decide which watchlist tickers a piece of text mentions."""

    def __init__(self, watchlist: Watchlist):
        self._terms = [(t.symbol, t.match_terms()) for t in watchlist.tickers]

    def tags(self, *texts: str | None) -> list[str]:
        blob = " ".join(t for t in texts if t).lower()
        hits: list[str] = []
        for symbol, terms in self._terms:
            if any(term in blob for term in terms):
                hits.append(symbol)
        return hits


class Collector(ABC):
    """Base class. Subclasses implement collect(); run() handles storage,
    dedupe, ticker tagging, and health recording with full error isolation."""

    def __init__(
        self,
        source: Source,
        settings: Settings,
        http: HttpClient,
        tagger: TickerTagger,
    ):
        self.source = source
        self.settings = settings
        self.http = http
        self.tagger = tagger

    @abstractmethod
    def collect(self) -> list[Item]:
        """Fetch and return normalized items. May raise; run() handles errors."""
        raise NotImplementedError

    # --- shared run wrapper -------------------------------------------------
    def run(self, conn: sqlite3.Connection) -> dict:
        """Collect, store, tag, and record health. Never raises for ordinary
        source failures — those are captured to source_health."""
        run_at = utc_now_iso()
        status = "ok"
        error: str | None = None
        stored = 0
        found = 0

        try:
            items = self.collect()
            found = len(items)
            for item in items:
                item.finalize()
                item_id = db.upsert_item(conn, item.as_row())
                if item_id is None:
                    continue  # duplicate on (source_id, external_id)
                stored += 1
                symbols = self.tagger.tags(item.title, item.body)
                if symbols:
                    db.tag_item_tickers(conn, item_id, symbols)
        except SourceSkipped as exc:
            status = "skipped"
            error = str(exc)
        except SourceBlocked as exc:
            status = "blocked"
            error = str(exc)
        except Exception as exc:  # noqa: BLE001 - isolate every source failure
            status = "error"
            error = f"{type(exc).__name__}: {exc}"

        # Flag sources that keep returning nothing.
        if status == "ok" and found == 0:
            threshold = self.settings.collection.zero_item_runs_before_flag
            # +1 because this run's zero isn't recorded yet.
            if db.consecutive_zero_runs(conn, self.source.id) + 1 >= threshold:
                status = "possibly_broken"

        db.record_source_health(conn, self.source.id, run_at, status, found, error)
        return {
            "source_id": self.source.id,
            "status": status,
            "found": found,
            "stored": stored,
            "error": error,
        }
