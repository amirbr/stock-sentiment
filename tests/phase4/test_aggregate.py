"""Phase 4 test gate: weighted-sentiment math (duplicates excluded),
change-vs-previous-day, top topics, cited summaries, and alerts."""
import json

import pytest

from src import db
from src.config import Ticker, Watchlist
from src.pipeline.aggregate import aggregate_symbol_day, store_day_agg, aggregate_day
from src.pipeline.summary import write_summary
from src.pipeline.alerts import detect_alerts
from src.pipeline.aggregate import DayAgg

WL = Watchlist(tickers=[Ticker(symbol="NVDA", names=["Nvidia"])])


@pytest.fixture()
def path(tmp_path):
    p = str(tmp_path / "t.db")
    db.init_db(p)
    with db.get_conn(p) as conn:
        db.upsert_source(conn, {"id": "analyst", "type": "rss", "url": None,
                                "kind": "analyst", "weight": 1.0, "enabled": True})
        db.upsert_source(conn, {"id": "community", "type": "rss", "url": None,
                                "kind": "community", "weight": 0.5, "enabled": True})
    return p


def _item(path, ext, source_id, title, url, day, sentiment, confidence, topic,
          duplicate_of=None, symbol="NVDA"):
    with db.get_conn(path) as conn:
        iid = db.upsert_item(conn, {
            "source_id": source_id, "external_id": ext, "url": url, "author": None,
            "title": title, "body": "b", "published_at": None,
            "fetched_at": f"{day}T12:00:00+00:00", "content_hash": ext,
            "source_sentiment": None})
        db.tag_item_tickers(conn, iid, [symbol])
        db.insert_analysis(conn, {"item_id": iid, "model": "m", "analyzed_at": "t",
            "sentiment": sentiment, "topic": topic, "claim_type": "opinion",
            "confidence": confidence, "duplicate_of": duplicate_of, "bot_suspect": 0})
        return iid


def test_weighted_sentiment_excludes_duplicates(path):
    # analyst(w=1.0): sentiment +0.8 conf 1.0  -> w=1.0
    # community(w=0.5): sentiment -0.4 conf 0.5 -> w=0.25
    # duplicate(w ignored): sentiment -1.0 but duplicate_of set -> EXCLUDED
    _item(path, "a", "analyst", "A", "http://a", "2026-11-14", 0.8, 1.0, "earnings")
    _item(path, "b", "community", "B", "http://b", "2026-11-14", -0.4, 0.5, "product")
    _item(path, "c", "community", "C", "http://c", "2026-11-14", -1.0, 1.0, "product",
          duplicate_of=1)
    with db.get_conn(path) as conn:
        agg = aggregate_symbol_day(conn, "NVDA", "2026-11-14")
    # expected = (1.0*0.8 + 0.25*-0.4) / (1.0 + 0.25) = (0.8 - 0.1)/1.25 = 0.56
    assert agg.weighted_sentiment == pytest.approx(0.56, abs=1e-4)
    assert agg.n_items == 2            # duplicate excluded from count
    assert agg.n_unique_sources == 2


def test_top_topics_counted(path):
    _item(path, "a", "analyst", "A", "http://a", "2026-11-14", 0.1, 1.0, "product")
    _item(path, "b", "analyst", "B", "http://b", "2026-11-14", 0.1, 1.0, "product")
    _item(path, "c", "analyst", "C", "http://c", "2026-11-14", 0.1, 1.0, "earnings")
    with db.get_conn(path) as conn:
        agg = aggregate_symbol_day(conn, "NVDA", "2026-11-14")
    assert agg.top_topics[0] == "product"


def test_sentiment_change_vs_previous_day(path):
    _item(path, "d1", "analyst", "D1", "http://d1", "2026-11-13", 0.2, 1.0, "macro")
    _item(path, "d2", "analyst", "D2", "http://d2", "2026-11-14", 0.6, 1.0, "macro")
    # aggregate day 1 first so day 2 can diff against it
    aggregate_day("2026-11-13", WL, path)
    aggregate_day("2026-11-14", WL, path)
    with db.get_conn(path) as conn:
        row = conn.execute("SELECT sentiment_change FROM daily_summary "
                           "WHERE symbol='NVDA' AND date='2026-11-14'").fetchone()
    assert row["sentiment_change"] == pytest.approx(0.4, abs=1e-4)  # 0.6 - 0.2


def test_summary_always_cites_links(path):
    _item(path, "a", "analyst", "Nvidia beats", "http://example.com/a", "2026-11-14", 0.8, 1.0, "earnings")
    _item(path, "b", "analyst", "Nvidia guidance", "http://example.com/b", "2026-11-14", -0.5, 0.9, "management")
    with db.get_conn(path) as conn:
        agg = aggregate_symbol_day(conn, "NVDA", "2026-11-14")
        rows = db.analyzed_items_for_day(conn, "NVDA", "2026-11-14")

    class FakeSummary:
        def summarize(self, prompt):
            from src.llm.provider import LLMResult
            return LLMResult(data={"text": "Coverage was mixed today."})

    text = write_summary(FakeSummary(), "NVDA", agg, rows)
    assert "http://example.com/a" in text and "http://example.com/b" in text
    assert "Not investment advice" in text


def test_summary_fallback_without_provider(path):
    _item(path, "a", "analyst", "Nvidia news", "http://example.com/a", "2026-11-14", 0.3, 1.0, "product")
    with db.get_conn(path) as conn:
        agg = aggregate_symbol_day(conn, "NVDA", "2026-11-14")
        rows = db.analyzed_items_for_day(conn, "NVDA", "2026-11-14")
    text = write_summary(None, "NVDA", agg, rows)   # no provider -> template
    assert "NVDA" in text and "http://example.com/a" in text


def test_sentiment_shift_alert(path):
    with db.get_conn(path) as conn:
        db.upsert_daily_summary(conn, {"symbol": "NVDA", "date": "2026-11-14",
            "n_items": 3, "n_unique_sources": 2, "weighted_sentiment": -0.5,
            "sentiment_change": -0.6, "top_topics": json.dumps(["earnings"]),
            "summary_text": None})
        alerts = detect_alerts(conn, "2026-11-14", today="2026-11-14")
    kinds = [(a.kind, a.symbol) for a in alerts]
    assert ("sentiment_shift", "NVDA") in kinds
