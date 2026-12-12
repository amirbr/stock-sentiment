# Stock Sentiment & Verification System

A personal tool that monitors what news, analysts, and communities say about a
short watchlist of stocks, summarizes it, and **verifies factual claims against
official data**. It reports *what is being said* — it does **not** predict prices
or give investment advice.

> **Information only. Not investment advice.**
> Sentiment is not a prediction. No probability/forecast is shown until a
> Phase 6 backtest proves a statistically meaningful signal.

See `stock_sentiment_project_spec.pdf` for the full spec. Build status: **Phases 1–5
complete** (Collection, Analysis, Claim verification, Aggregation + daily summary,
Web dashboard) plus a **Phase 6 backtesting scaffold** (runnable; deferred — it only
produces meaningful results once months of history accumulate).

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

# Per-item analysis (Phase 2; needs Ollama running, see below):
python -m src.run_analyze

# Claim extraction + verification (Phase 3):
python -m src.run_verify

# Daily aggregation + written summary + alerts (Phase 4):
python -m src.run_summary [YYYY-MM-DD]

# Web dashboard (Phase 5) at http://localhost:8077:
uvicorn src.web.app:app --port 8077

# Backtest (Phase 6; honest "no reliable signal" until data accumulates):
python -m src.run_backtest

# Scheduler — runs the whole pipeline twice daily (10:30 & 15:00 ET, weekdays):
python -m src.scheduler          # start (blocking)
python -m src.scheduler --now    # run the full pipeline once, now

# Tests:
python -m pytest -q                 # all
python -m pytest tests/phase1 -q    # a single phase
```

### Phase 2 analysis (local LLM)
Per-item analysis runs on a **local model via Ollama** (free, private). Install
Ollama and pull the model named in `config/settings.yaml` (`llm.ollama_model`,
default `llama3.2:latest`):
```bash
ollama pull llama3.2:latest
```
`run_analyze` prefilters tagged, unanalyzed items, asks the model for strict JSON
(`tickers, sentiment, topic, claim_type, confidence, key_claims, bot_suspect`),
validates it (retry once, else store unanalyzed), caches by `content_hash` to
avoid re-analyzing duplicates, flags likely bots, and logs tokens + estimated
cost to `llm_usage`. Daily/monthly USD caps (`llm.daily_usd_cap` /
`monthly_usd_cap`) stop analysis when a paid provider is used — collection keeps
running. Switch providers via `llm.per_item_provider` / `summary_provider`
(`ollama` | `anthropic`).

### Phase 3 claim verification (honest by design)
`run_verify` fetches earnings (yfinance → `earnings_results`), extracts checkable
factual claims from analyzed items via the LLM (→ `claims`), then labels each
`verified | contradicted | unverifiable | pending`. Verification is deliberately
**conservative**: it asserts verified/contradicted only when the check is
unambiguous — earnings beat/miss against reported EPS, or a price crossing a
plausible `$` level on a date. Cumulative/relative claims ("down 47% from its
high"), forward-looking guidance, and announcements we can't check against
official data are reported `unverifiable` or `pending` rather than guessed. This
follows the spec's rule that silent/misleading conclusions must never skew results.

### Phase 4 aggregation + daily summary
`run_summary [YYYY-MM-DD]` rolls up each ticker's day into `daily_summary`:
`weighted_sentiment = Σ(source_weight × confidence × sentiment) / Σ(source_weight ×
confidence)` with duplicates excluded, plus change vs. the prior day, top topics,
and item/source counts. It then writes a short, neutral **daily summary that always
cites source links** and never forecasts or advises (via the configured summary
provider — Anthropic — falling back to a factual template when no key is set), and
emits **alerts** for sharp sentiment shifts and upcoming earnings. Days are bucketed
by `fetched_at`. Note: items mentioning several tickers are counted for each, so a
ticker's cited sources may include multi-company articles.

### Phase 5 web dashboard
A local, read-only FastAPI + Jinja2 + Chart.js dashboard (`uvicorn src.web.app:app`),
light card-based UI with a visual sentiment bar (−1…+1), Positive/Neutral/Negative
badges, and a "data fresh" status chip:
- **Home** (`/`) — one card per ticker: company name, weighted sentiment with a
  bar + badge, change vs. yesterday, latest price with daily move, top 3 topics,
  item/source counts, and a "how to read this (not a prediction)" explainer.
- **Ticker** (`/ticker/{symbol}`) — sentiment trend chart, daily summary,
  verified/contradicted/pending claims, and key items with links.
- **Source health** (`/health`) — last status, items, and error count per source.
- A **stale-data / source-down banner** appears when the newest item is older than
  `STALE_HOURS` (18) or any source's latest run was not ok/skipped.
- Every page footer reads *"Information only. Not investment advice."*

### Phase 6 backtesting (scaffold, deferred)
`run_backtest` joins daily sentiment with **forward** price returns at 1/3/5 trading
days, per ticker and per source kind (analyst/news/community/all), testing **both
directions** (sentiment may be contrarian). It reports Pearson correlation, a 95%
Fisher-z confidence interval, hit rate, and sample size, with a train/test split
helper. **Honesty gate:** it claims a signal only when the sample is ≥30 and the CI
excludes zero; otherwise it reports *"no reliable signal found"* and **no
probability is produced anywhere in the system**. Pure-Python stats (no scipy).
This only yields meaningful results after months of collection — today it correctly
reports no signal.

### Scheduling (twice daily)
`python -m src.scheduler` runs the full pipeline — collect → analyze →
earnings/claims → aggregate + summary — at the times in `config/settings.yaml`
(`schedule.runs`, default **10:30** and **15:00 America/New_York**, weekdays).
Each stage is isolated so one failure never aborts the rest. Prefer a process
manager (launchd/systemd) to keep it running, or use plain cron instead:

```cron
# ~1h after open and ~1h before close, Mon–Fri, New York time
CRON_TZ=America/New_York
30 10 * * 1-5  cd /path/to/stock-sentiment && .venv/bin/python -m src.scheduler --now
0  15 * * 1-5  cd /path/to/stock-sentiment && .venv/bin/python -m src.scheduler --now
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
