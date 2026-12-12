"""Phase 5 test gate: routes return 200 with data, footer on every page,
and the stale-data banner shows/hides correctly."""
import json
import os
from datetime import datetime, timezone, timedelta

import pytest
from fastapi.testclient import TestClient

from src import db
from src.web.app import app

FOOTER = "Not investment advice"


def _seed(path, fetched_at):
    db.init_db(path)
    with db.get_conn(path) as conn:
        db.upsert_source(conn, {"id": "nasdaq", "type": "rss", "url": None,
                                "kind": "news", "weight": 0.6, "enabled": True})
        db.record_source_health(conn, "nasdaq", fetched_at, "ok", 5, None)
        iid = db.upsert_item(conn, {"source_id": "nasdaq", "external_id": "e1",
            "url": "http://example.com/x", "author": None, "title": "Nvidia jumps",
            "body": "b", "published_at": None, "fetched_at": fetched_at,
            "content_hash": "h1", "source_sentiment": None})
        db.tag_item_tickers(conn, iid, ["NVDA"])
        db.insert_analysis(conn, {"item_id": iid, "model": "m", "analyzed_at": "t",
            "sentiment": 0.5, "topic": "product", "claim_type": "fact",
            "confidence": 0.9, "duplicate_of": None, "bot_suspect": 0})
        db.upsert_price(conn, {"symbol": "NVDA", "date": "2026-11-14", "open": 1,
            "high": 1, "low": 1, "close": 160.0, "volume": 1})
        db.upsert_daily_summary(conn, {"symbol": "NVDA", "date": "2026-11-14",
            "n_items": 1, "n_unique_sources": 1, "weighted_sentiment": 0.5,
            "sentiment_change": 0.2, "top_topics": json.dumps(["product"]),
            "summary_text": "NVDA mood positive. Sources: [1] http://example.com/x"})
        db.insert_claim(conn, {"item_id": iid, "symbol": "NVDA",
            "claim_text": "NVDA below 165", "status": "verified",
            "evidence": "close 160 vs 165", "checked_at": "t",
            "category": "price_move", "direction": "below", "value": 165.0,
            "horizon": "past", "event_date": "2026-11-14"})


@pytest.fixture()
def client(tmp_path, monkeypatch):
    path = str(tmp_path / "web.db")
    monkeypatch.setenv("DB_PATH", path)
    fresh = datetime.now(timezone.utc).isoformat()
    _seed(path, fresh)
    return TestClient(app)


def test_home_ok_and_footer(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "NVDA" in r.text
    assert FOOTER in r.text


def test_ticker_page_shows_summary_and_claim(client):
    r = client.get("/ticker/NVDA")
    assert r.status_code == 200
    assert "Daily summary" in r.text
    assert "NVDA below 165" in r.text          # claim shown
    assert "http://example.com/x" in r.text    # source link present
    assert FOOTER in r.text


def test_health_page_lists_source(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert "nasdaq" in r.text and FOOTER in r.text


def test_fresh_data_has_no_stale_banner(client):
    r = client.get("/")
    assert "Data may be stale" not in r.text


def test_stale_data_shows_banner(tmp_path, monkeypatch):
    path = str(tmp_path / "old.db")
    monkeypatch.setenv("DB_PATH", path)
    old = (datetime.now(timezone.utc) - timedelta(hours=48)).isoformat()
    _seed(path, old)
    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 200
    assert "Data may be stale" in r.text and FOOTER in r.text
