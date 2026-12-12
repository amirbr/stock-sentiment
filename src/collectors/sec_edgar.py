"""SEC EDGAR filings collector.

Uses the free EDGAR submissions API. SEC requires a descriptive User-Agent
(set SEC_USER_AGENT in .env, e.g. "Name email"). We fetch the most recent
filings for each watchlist ticker and store them as items.

Ticker->CIK mapping comes from EDGAR's published company_tickers.json.
"""
from __future__ import annotations

import json

from ..config import Source, Watchlist, env, load_watchlist
from .base import Collector, HttpClient, Item, TickerTagger

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
FILING_INDEX_URL = (
    "https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany"
    "&CIK={cik:010d}&type=&dateb=&owner=include&count=10"
)
MAX_FILINGS_PER_TICKER = 10


class SecEdgarCollector(Collector):
    def __init__(self, source: Source, settings, http: HttpClient, tagger: TickerTagger,
                 watchlist: Watchlist | None = None):
        super().__init__(source, settings, http, tagger)
        self._watchlist = watchlist or load_watchlist()
        # SEC wants a descriptive UA; override the generic one if provided.
        ua = env("SEC_USER_AGENT")
        if ua:
            self.http._client.headers["User-Agent"] = ua

    def _cik_map(self) -> dict[str, int]:
        resp = self.http.get(TICKERS_URL)
        data = json.loads(resp.content)
        out: dict[str, int] = {}
        for row in data.values():
            out[row["ticker"].upper()] = int(row["cik_str"])
        return out

    def collect(self) -> list[Item]:
        cik_map = self._cik_map()
        items: list[Item] = []
        for ticker in self._watchlist.tickers:
            cik = cik_map.get(ticker.symbol.upper())
            if cik is None:
                continue
            resp = self.http.get(SUBMISSIONS_URL.format(cik=cik))
            data = json.loads(resp.content)
            recent = data.get("filings", {}).get("recent", {})
            forms = recent.get("form", [])
            dates = recent.get("filingDate", [])
            accnos = recent.get("accessionNumber", [])
            docs = recent.get("primaryDocument", [])
            for i in range(min(MAX_FILINGS_PER_TICKER, len(forms))):
                accno = accnos[i]
                accno_nodash = accno.replace("-", "")
                doc = docs[i] if i < len(docs) else ""
                url = (
                    f"https://www.sec.gov/Archives/edgar/data/{cik}/"
                    f"{accno_nodash}/{doc}"
                )
                title = f"{ticker.symbol} {forms[i]} filed {dates[i]}"
                item = Item(
                    source_id=self.source.id,
                    external_id=accno,
                    url=url,
                    author="SEC EDGAR",
                    title=title,
                    body=f"Form {forms[i]} for {ticker.symbol} (CIK {cik}).",
                    published_at=dates[i],
                )
                items.append(item)
        return items
