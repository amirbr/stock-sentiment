"""Phase 1 test gate: schema, dedupe, ticker tagging, failure isolation,
and the zero-items flag. No network access — collectors are faked."""
import sqlite3

import pytest

from src import db
from src.config import Settings, Source, Ticker, Watchlist
from src.collectors.base import (
    Collector,
    Item,
    SourceBlocked,
    TickerTagger,
    compute_content_hash,
)


@pytest.fixture()
def conn(tmp_path):
    path = tmp_path / "test.db"
    db.init_db(path)
    c = db.connect(path)
    yield c
    c.close()


def _item(source_id="s1", external_id="e1", title="hello", body="world"):
    return Item(source_id=source_id, external_id=external_id,
                title=title, body=body).finalize()


# ---------------------------- schema ----------------------------
def test_schema_creates_all_tables(conn):
    names = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    expected = {"sources", "items", "item_tickers", "analysis", "claims",
                "prices", "daily_summary", "source_health", "earnings_calendar"}
    assert expected.issubset(names)


# ---------------------------- dedupe ----------------------------
def test_upsert_item_dedupes_on_source_external_id(conn):
    first = db.upsert_item(conn, _item().as_row())
    second = db.upsert_item(conn, _item().as_row())  # same (source_id, external_id)
    assert first is not None
    assert second is None  # duplicate -> not stored again
    n = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    assert n == 1


def test_content_hash_is_stable_and_detectable(conn):
    h1 = compute_content_hash("Tesla beats", "Strong quarter")
    h2 = compute_content_hash("  tesla   BEATS ", "strong   quarter")
    assert h1 == h2  # normalization makes these equal
    db.upsert_item(conn, _item(title="Tesla beats", body="Strong quarter").as_row())
    assert db.content_hash_exists(conn, h1) is True
    assert db.content_hash_exists(conn, "nope") is False


# ------------------------- ticker tagging -----------------------
def test_ticker_tagger_matches_symbol_name_keyword():
    wl = Watchlist(tickers=[
        Ticker(symbol="TSLA", names=["Tesla"], keywords=["Cybertruck"]),
        Ticker(symbol="NVDA", names=["Nvidia"], keywords=["Blackwell"]),
    ])
    tagger = TickerTagger(wl)
    assert tagger.tags("TSLA to the moon") == ["TSLA"]
    assert tagger.tags("New Cybertruck spotted") == ["TSLA"]
    assert set(tagger.tags("Nvidia and Tesla partner")) == {"TSLA", "NVDA"}
    assert tagger.tags("Unrelated news about oil") == []


# --------------------- failure isolation ------------------------
class _FakeCollector(Collector):
    def __init__(self, source, settings, tagger, items=None, raise_exc=None):
        super().__init__(source, settings, http=None, tagger=tagger)
        self._items = items or []
        self._raise = raise_exc

    def collect(self):
        if self._raise:
            raise self._raise
        return self._items


def _settings():
    return Settings()


def _tagger():
    return TickerTagger(Watchlist(tickers=[Ticker(symbol="TSLA", names=["Tesla"])]))


def test_one_failing_source_does_not_stop_others(conn):
    settings, tagger = _settings(), _tagger()
    good = _FakeCollector(
        Source(id="good", type="rss"), settings, tagger,
        items=[Item(source_id="good", external_id="g1",
                    title="Tesla up", body="x").finalize()],
    )
    bad = _FakeCollector(
        Source(id="bad", type="rss"), settings, tagger,
        raise_exc=RuntimeError("boom"),
    )
    blocked = _FakeCollector(
        Source(id="blocked", type="rss"), settings, tagger,
        raise_exc=SourceBlocked("403"),
    )

    r_good = good.run(conn)
    r_bad = bad.run(conn)
    r_blocked = blocked.run(conn)

    assert r_good["status"] == "ok" and r_good["stored"] == 1
    assert r_bad["status"] == "error" and "boom" in r_bad["error"]
    assert r_blocked["status"] == "blocked"

    # Health rows recorded for all three.
    rows = {r["source_id"]: r["status"] for r in
            conn.execute("SELECT source_id, status FROM source_health").fetchall()}
    assert rows == {"good": "ok", "bad": "error", "blocked": "blocked"}
    # The good item was tagged to TSLA.
    sym = conn.execute("SELECT symbol FROM item_tickers").fetchone()[0]
    assert sym == "TSLA"


# --------------------- zero-items flag --------------------------
def test_zero_items_flagged_after_threshold(conn):
    settings, tagger = _settings(), _tagger()
    empty = _FakeCollector(Source(id="empty", type="rss"), settings, tagger, items=[])
    threshold = settings.collection.zero_item_runs_before_flag  # default 3

    statuses = [empty.run(conn)["status"] for _ in range(threshold)]
    # First (threshold-1) runs are ok; the run that reaches the threshold flags.
    assert statuses[-1] == "possibly_broken"
    assert statuses[0] == "ok"
