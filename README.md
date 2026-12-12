# Stock Sentiment & Verification System

A personal tool that monitors what news, analysts, and communities say about a
short watchlist of stocks, summarizes it, and **verifies factual claims against
official data**. It reports *what is being said* — it does **not** predict prices
or give investment advice.

> **Information only. Not investment advice.**
> Sentiment is not a prediction. No probability/forecast is shown until a
> Phase 6 backtest proves a statistically meaningful signal.

See `stock_sentiment_project_spec.pdf` for the full spec. Build status: **Phase 1
(Collection) complete.** Phases 2–6 are planned (see the project plan).

## Requirements
- Python 3.11+
- (Optional) [Ollama](https://ollama.com) for local Phase-2 analysis
- (Optional) A free Reddit "script" app for the Reddit collector
- (Optional) An Anthropic API key for Phase-4 daily summaries

## Setup
```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # then fill in values (all optional for Phase 1)
```

`.env` keys (see `.env.example`): `SEC_USER_AGENT` (recommended — SEC asks for a
descriptive agent), `REDDIT_CLIENT_ID`/`REDDIT_CLIENT_SECRET`, `ANTHROPIC_API_KEY`,
`OLLAMA_*`, `DB_PATH`. **Never commit `.env`.**

## Configuration
- `config/watchlist.yaml` — tickers, aliases, keywords (used for ticker tagging + prefilter).
- `config/sources.yaml` — the sources to collect from. Each has `type`, `kind`,
  `weight`, `enabled`. RSS sources can be a fixed `url` or a `url_template` with
  `{symbol}`/`{query}` + `per_ticker: true`.
- `config/settings.yaml` — HTTP timeouts/retries/rate limits, zero-item flag
  threshold, price lookback, and (later phases) LLM + schedule settings.

## Running
```bash
# One collection pass (used by the scheduler, twice daily):
python -m src.run_collect

# Phase 1 tests:
python -m pytest tests/phase1 -q
```
`run_collect` creates the SQLite DB (`data/stock_sentiment.db`) on first run,
collects from every enabled source with full error isolation, stores raw items
and prices, tags items to tickers, and records per-source health. Running it
twice does **not** create duplicate items.

## How it works (Phase 1)
- **`src/db.py`** — SQLite schema (portable SQL) + helpers. `items` is keyed
  `UNIQUE(source_id, external_id)`; `upsert_item` enforces dedupe. Every raw item
  is stored from day one — history cannot be recreated later.
- **`src/collectors/base.py`** — `Collector` base class with HTTP timeouts,
  retries + exponential backoff, per-host rate limiting, **robots.txt checking**,
  content hashing, ticker tagging, and a `run()` wrapper that isolates failures
  into `source_health`.
- **Collectors**: `rss`, `reddit` (PRAW; skips if no creds), `sec_edgar`
  (EDGAR API; descriptive UA), `prices` (yfinance → `prices`), `stocktwits`
  (public JSON API), `hacker_news` (Algolia API), `web_page` (trafilatura fallback).

### Ground rules enforced
Official APIs/RSS first · respect robots.txt (we **do not** circumvent blocks —
a blocked source is logged and skipped) · clear User-Agent + rate limiting · no
secrets in code · one failing source never stops the others · a source returning
zero items for 3 consecutive runs is flagged `possibly_broken`.

## Source status (live probe 2026-11-14)
- **Working, no account:** Nasdaq (per-symbol), Seeking Alpha (per-symbol + market
  currents), Benzinga, MarketWatch, Investing.com, Bing News, StockTwits (API),
  Hacker News (API), SEC EDGAR, yfinance prices.
- **Removed — robots.txt blocked (respected, not circumvented):** Yahoo Finance,
  Google News, CNBC, Motley Fool.
- **Skipped until configured:** Reddit (add a free app's credentials to `.env`).
- We rely only on RSS and official/public APIs — **no scraping**.

## Roadmap
Phase 2 analysis (local LLM) · Phase 3 claim verification · Phase 4 aggregation +
daily summaries · Phase 5 web dashboard · Phase 6 backtesting (deferred until
months of data accumulate). Each phase ships with its own passing test suite.
