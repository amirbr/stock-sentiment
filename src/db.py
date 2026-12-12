"""SQLite schema creation and helpers.

SQL is kept portable (no SQLite-only features in the schema) so a later move to
PostgreSQL is straightforward. All timestamps are stored as ISO-8601 UTC strings.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id      TEXT PRIMARY KEY,
    type    TEXT NOT NULL,
    url     TEXT,
    kind    TEXT,
    weight  REAL DEFAULT 0.5,
    enabled INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS items (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id    TEXT NOT NULL,
    external_id  TEXT NOT NULL,
    url          TEXT,
    author       TEXT,
    title        TEXT,
    body         TEXT,
    published_at TEXT,
    fetched_at   TEXT,
    content_hash TEXT,
    source_sentiment TEXT,     -- source-declared label if any (e.g. StockTwits Bullish/Bearish)
    UNIQUE (source_id, external_id)
);
CREATE INDEX IF NOT EXISTS idx_items_published_at ON items (published_at);
CREATE INDEX IF NOT EXISTS idx_items_content_hash ON items (content_hash);

CREATE TABLE IF NOT EXISTS item_tickers (
    item_id INTEGER NOT NULL,
    symbol  TEXT NOT NULL,
    PRIMARY KEY (item_id, symbol)
);
CREATE INDEX IF NOT EXISTS idx_item_tickers_symbol ON item_tickers (symbol);

CREATE TABLE IF NOT EXISTS analysis (
    item_id      INTEGER PRIMARY KEY,
    model        TEXT,
    analyzed_at  TEXT,
    sentiment    REAL,
    topic        TEXT,
    claim_type   TEXT,
    confidence   REAL,
    duplicate_of INTEGER,
    bot_suspect  INTEGER
);

CREATE TABLE IF NOT EXISTS claims (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id    INTEGER NOT NULL,
    symbol     TEXT,
    claim_text TEXT,
    status     TEXT,            -- verified | contradicted | unverifiable | pending
    evidence   TEXT,
    checked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_claims_symbol ON claims (symbol);

CREATE TABLE IF NOT EXISTS prices (
    symbol TEXT NOT NULL,
    date   TEXT NOT NULL,
    open   REAL,
    high   REAL,
    low    REAL,
    close  REAL,
    volume REAL,
    PRIMARY KEY (symbol, date)
);

CREATE TABLE IF NOT EXISTS daily_summary (
    symbol             TEXT NOT NULL,
    date               TEXT NOT NULL,
    n_items            INTEGER,
    n_unique_sources   INTEGER,
    weighted_sentiment REAL,
    sentiment_change   REAL,
    top_topics         TEXT,
    summary_text       TEXT,
    PRIMARY KEY (symbol, date)
);

CREATE TABLE IF NOT EXISTS source_health (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id   TEXT NOT NULL,
    run_at      TEXT,
    status      TEXT,          -- ok | easy | hard | unusable | blocked | error | skipped
    items_found INTEGER,
    error       TEXT
);
CREATE INDEX IF NOT EXISTS idx_source_health_source ON source_health (source_id, run_at);

CREATE TABLE IF NOT EXISTS earnings_calendar (
    symbol      TEXT NOT NULL,
    date        TEXT NOT NULL,
    time_of_day TEXT,
    PRIMARY KEY (symbol, date)
);

CREATE TABLE IF NOT EXISTS earnings_results (
    symbol        TEXT NOT NULL,
    date          TEXT NOT NULL,   -- earnings date (ISO)
    period        TEXT,
    eps_estimate  REAL,
    eps_actual    REAL,
    surprise_pct  REAL,
    PRIMARY KEY (symbol, date)
);

CREATE TABLE IF NOT EXISTS llm_usage (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    run_at            TEXT,
    phase             TEXT,       -- analyze | summary
    model             TEXT,
    items             INTEGER,
    prompt_tokens     INTEGER,
    completion_tokens INTEGER,
    est_cost_usd      REAL
);
CREATE INDEX IF NOT EXISTS idx_llm_usage_run_at ON llm_usage (run_at);
"""


def connect(db_path: str | Path) -> sqlite3.Connection:
    """Open a connection with sensible defaults (WAL, foreign keys, Row factory)."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db(db_path: str | Path) -> None:
    """Create all tables if they do not exist, then run lightweight migrations."""
    conn = connect(db_path)
    try:
        conn.executescript(SCHEMA)
        _migrate(conn)
        conn.commit()
    finally:
        conn.close()


def _column_names(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _migrate(conn: sqlite3.Connection) -> None:
    """Idempotent, additive migrations for databases created before a column existed."""
    if "source_sentiment" not in _column_names(conn, "items"):
        conn.execute("ALTER TABLE items ADD COLUMN source_sentiment TEXT")
    claim_cols = _column_names(conn, "claims")
    for col, decl in (
        ("category", "TEXT"), ("direction", "TEXT"),
        ("value", "REAL"), ("horizon", "TEXT"), ("event_date", "TEXT"),
    ):
        if col not in claim_cols:
            conn.execute(f"ALTER TABLE claims ADD COLUMN {col} {decl}")


@contextmanager
def get_conn(db_path: str | Path) -> Iterator[sqlite3.Connection]:
    """Context-managed connection that commits on success and always closes."""
    conn = connect(db_path)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def upsert_source(conn: sqlite3.Connection, source: dict) -> None:
    """Insert or update a source row from a sources.yaml-style dict."""
    conn.execute(
        """
        INSERT INTO sources (id, type, url, kind, weight, enabled)
        VALUES (:id, :type, :url, :kind, :weight, :enabled)
        ON CONFLICT(id) DO UPDATE SET
            type=excluded.type, url=excluded.url, kind=excluded.kind,
            weight=excluded.weight, enabled=excluded.enabled
        """,
        {
            "id": source["id"],
            "type": source.get("type"),
            "url": source.get("url") or source.get("url_template"),
            "kind": source.get("kind"),
            "weight": source.get("weight", 0.5),
            "enabled": 1 if source.get("enabled", True) else 0,
        },
    )


def upsert_item(conn: sqlite3.Connection, item: dict) -> Optional[int]:
    """Insert a raw item, ignoring duplicates on (source_id, external_id).

    Returns the item id if newly inserted, or None if it already existed
    (duplicate). This is the single choke point that enforces "store every
    item from day one" plus dedupe.
    """
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO items
            (source_id, external_id, url, author, title, body,
             published_at, fetched_at, content_hash, source_sentiment)
        VALUES
            (:source_id, :external_id, :url, :author, :title, :body,
             :published_at, :fetched_at, :content_hash, :source_sentiment)
        """,
        item,
    )
    if cur.rowcount == 0:
        return None  # duplicate (source_id, external_id)
    return cur.lastrowid


def content_hash_exists(conn: sqlite3.Connection, content_hash: str) -> bool:
    """True if any item already stores this content_hash (near-dupe guard)."""
    if not content_hash:
        return False
    row = conn.execute(
        "SELECT 1 FROM items WHERE content_hash = ? LIMIT 1", (content_hash,)
    ).fetchone()
    return row is not None


def tag_item_tickers(conn: sqlite3.Connection, item_id: int, symbols: list[str]) -> None:
    for symbol in symbols:
        conn.execute(
            "INSERT OR IGNORE INTO item_tickers (item_id, symbol) VALUES (?, ?)",
            (item_id, symbol),
        )


def record_source_health(
    conn: sqlite3.Connection,
    source_id: str,
    run_at: str,
    status: str,
    items_found: int,
    error: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO source_health (source_id, run_at, status, items_found, error)
        VALUES (?, ?, ?, ?, ?)
        """,
        (source_id, run_at, status, items_found, error),
    )


def upsert_price(conn: sqlite3.Connection, row: dict) -> None:
    conn.execute(
        """
        INSERT INTO prices (symbol, date, open, high, low, close, volume)
        VALUES (:symbol, :date, :open, :high, :low, :close, :volume)
        ON CONFLICT(symbol, date) DO UPDATE SET
            open=excluded.open, high=excluded.high, low=excluded.low,
            close=excluded.close, volume=excluded.volume
        """,
        row,
    )


# --------------------------- Phase 2: analysis helpers ---------------------------
def select_unanalyzed_items(conn: sqlite3.Connection, limit: int) -> list[sqlite3.Row]:
    """Prefilter target set: items that mention a watchlist ticker (have an
    item_tickers row) and have not been analyzed yet. Oldest first."""
    return conn.execute(
        """
        SELECT i.* FROM items i
        WHERE EXISTS (SELECT 1 FROM item_tickers it WHERE it.item_id = i.id)
          AND NOT EXISTS (SELECT 1 FROM analysis a WHERE a.item_id = i.id)
        ORDER BY i.id ASC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()


def find_analysis_by_content_hash(
    conn: sqlite3.Connection, content_hash: str, exclude_item_id: int
) -> Optional[sqlite3.Row]:
    """Return an existing analysis for an item with the same content_hash
    (the cache / exact near-duplicate key). None if not found."""
    if not content_hash:
        return None
    return conn.execute(
        """
        SELECT a.* FROM analysis a
        JOIN items i ON i.id = a.item_id
        WHERE i.content_hash = ? AND a.item_id != ?
        ORDER BY a.item_id ASC
        LIMIT 1
        """,
        (content_hash, exclude_item_id),
    ).fetchone()


def insert_analysis(conn: sqlite3.Connection, row: dict) -> None:
    conn.execute(
        """
        INSERT OR REPLACE INTO analysis
            (item_id, model, analyzed_at, sentiment, topic, claim_type,
             confidence, duplicate_of, bot_suspect)
        VALUES
            (:item_id, :model, :analyzed_at, :sentiment, :topic, :claim_type,
             :confidence, :duplicate_of, :bot_suspect)
        """,
        row,
    )


def insert_llm_usage(conn: sqlite3.Connection, row: dict) -> None:
    conn.execute(
        """
        INSERT INTO llm_usage
            (run_at, phase, model, items, prompt_tokens, completion_tokens, est_cost_usd)
        VALUES
            (:run_at, :phase, :model, :items, :prompt_tokens, :completion_tokens, :est_cost_usd)
        """,
        row,
    )


def spend_since(conn: sqlite3.Connection, iso_cutoff: str) -> float:
    """Total estimated LLM spend (USD) recorded at/after an ISO timestamp."""
    row = conn.execute(
        "SELECT COALESCE(SUM(est_cost_usd), 0) FROM llm_usage WHERE run_at >= ?",
        (iso_cutoff,),
    ).fetchone()
    return float(row[0] or 0.0)


# --------------------------- Phase 4: aggregation helpers ---------------------------
def source_weights(conn: sqlite3.Connection) -> dict:
    return {r["id"]: (r["weight"] if r["weight"] is not None else 0.5)
            for r in conn.execute("SELECT id, weight FROM sources").fetchall()}


def analyzed_items_for_day(conn: sqlite3.Connection, symbol: str, day: str) -> list[sqlite3.Row]:
    """Analyzed, non-duplicate items mentioning `symbol` collected on `day`
    (bucketed by fetched_at date). Joins in the source weight."""
    return conn.execute(
        """
        SELECT i.id, i.url, i.title, i.source_id,
               a.sentiment, a.confidence, a.topic, a.bot_suspect,
               COALESCE(s.weight, 0.5) AS source_weight
        FROM items i
        JOIN item_tickers it ON it.item_id = i.id AND it.symbol = ?
        JOIN analysis a ON a.item_id = i.id AND a.duplicate_of IS NULL
        LEFT JOIN sources s ON s.id = i.source_id
        WHERE substr(i.fetched_at, 1, 10) = ?
        ORDER BY i.id ASC
        """,
        (symbol, day),
    ).fetchall()


def upsert_daily_summary(conn: sqlite3.Connection, row: dict) -> None:
    conn.execute(
        """
        INSERT INTO daily_summary
            (symbol, date, n_items, n_unique_sources, weighted_sentiment,
             sentiment_change, top_topics, summary_text)
        VALUES
            (:symbol, :date, :n_items, :n_unique_sources, :weighted_sentiment,
             :sentiment_change, :top_topics, :summary_text)
        ON CONFLICT(symbol, date) DO UPDATE SET
            n_items=excluded.n_items, n_unique_sources=excluded.n_unique_sources,
            weighted_sentiment=excluded.weighted_sentiment,
            sentiment_change=excluded.sentiment_change,
            top_topics=excluded.top_topics, summary_text=excluded.summary_text
        """,
        row,
    )


def prev_daily_summary(conn: sqlite3.Connection, symbol: str, day: str) -> Optional[sqlite3.Row]:
    return conn.execute(
        """
        SELECT * FROM daily_summary WHERE symbol = ? AND date < ?
        ORDER BY date DESC LIMIT 1
        """,
        (symbol, day),
    ).fetchone()


def upcoming_earnings(conn: sqlite3.Connection, today: str, within_days: int) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT symbol, date FROM earnings_calendar
        WHERE date >= ? AND julianday(date) - julianday(?) <= ?
        ORDER BY date ASC
        """,
        (today, today, within_days),
    ).fetchall()


# --------------------------- Phase 3: claims & earnings helpers ---------------------------
def items_for_claim_extraction(conn: sqlite3.Connection, limit: int) -> list[sqlite3.Row]:
    """Analyzed items that have no claims extracted yet."""
    return conn.execute(
        """
        SELECT i.* FROM items i
        JOIN analysis a ON a.item_id = i.id
        WHERE NOT EXISTS (SELECT 1 FROM claims c WHERE c.item_id = i.id)
        ORDER BY i.id ASC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()


def insert_claim(conn: sqlite3.Connection, row: dict) -> int:
    cur = conn.execute(
        """
        INSERT INTO claims
            (item_id, symbol, claim_text, status, evidence, checked_at,
             category, direction, value, horizon, event_date)
        VALUES
            (:item_id, :symbol, :claim_text, :status, :evidence, :checked_at,
             :category, :direction, :value, :horizon, :event_date)
        """,
        row,
    )
    return cur.lastrowid


def pending_claims(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM claims WHERE status = 'pending'").fetchall()


def update_claim_status(conn: sqlite3.Connection, claim_id: int, status: str,
                        evidence: str, checked_at: str) -> None:
    conn.execute(
        "UPDATE claims SET status = ?, evidence = ?, checked_at = ? WHERE id = ?",
        (status, evidence, checked_at, claim_id),
    )


def upsert_earnings_result(conn: sqlite3.Connection, row: dict) -> None:
    conn.execute(
        """
        INSERT INTO earnings_results (symbol, date, period, eps_estimate, eps_actual, surprise_pct)
        VALUES (:symbol, :date, :period, :eps_estimate, :eps_actual, :surprise_pct)
        ON CONFLICT(symbol, date) DO UPDATE SET
            period=excluded.period, eps_estimate=excluded.eps_estimate,
            eps_actual=excluded.eps_actual, surprise_pct=excluded.surprise_pct
        """,
        row,
    )


def nearest_earnings_result(conn: sqlite3.Connection, symbol: str, ref_date: str,
                            window_days: int = 10) -> Optional[sqlite3.Row]:
    """Earnings result for `symbol` whose date is closest to ref_date, within window."""
    return conn.execute(
        """
        SELECT * FROM earnings_results
        WHERE symbol = ? AND ABS(julianday(date) - julianday(?)) <= ?
        ORDER BY ABS(julianday(date) - julianday(?)) ASC
        LIMIT 1
        """,
        (symbol, ref_date, window_days, ref_date),
    ).fetchone()


def price_on_or_before(conn: sqlite3.Connection, symbol: str, date: str) -> Optional[sqlite3.Row]:
    return conn.execute(
        """
        SELECT * FROM prices WHERE symbol = ? AND date <= ?
        ORDER BY date DESC LIMIT 1
        """,
        (symbol, date),
    ).fetchone()


def last_two_closes(conn: sqlite3.Connection, symbol: str, date: str) -> list[sqlite3.Row]:
    """The two most recent price rows on/before `date` (for a daily-return check)."""
    return conn.execute(
        """
        SELECT * FROM prices WHERE symbol = ? AND date <= ?
        ORDER BY date DESC LIMIT 2
        """,
        (symbol, date),
    ).fetchall()


def consecutive_zero_runs(conn: sqlite3.Connection, source_id: str) -> int:
    """Count the most recent consecutive runs that found zero items.

    Used to flag a source as possibly broken/blocked after N zero runs.
    """
    rows = conn.execute(
        """
        SELECT items_found FROM source_health
        WHERE source_id = ?
        ORDER BY id DESC
        LIMIT 20
        """,
        (source_id,),
    ).fetchall()
    count = 0
    for r in rows:
        if (r["items_found"] or 0) == 0:
            count += 1
        else:
            break
    return count
