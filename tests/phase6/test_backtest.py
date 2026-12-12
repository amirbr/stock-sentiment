"""Phase 6 test gate: statistics correctness + the honesty signal gate.
Uses synthetic data so the logic is verified without real price history."""
import pytest

from src import db
from src.config import Ticker, Watchlist
from src.backtest.backtest import (
    pearson, fisher_ci, hit_rate, forward_return, evaluate, build_pairs,
    run_backtest, MIN_SAMPLE,
)

WL = Watchlist(tickers=[Ticker(symbol="NVDA", names=["Nvidia"])])


# ------------------------------- stats -------------------------------
def test_pearson_perfect_and_none():
    assert pearson([1, 2, 3], [2, 4, 6]) == pytest.approx(1.0)
    assert pearson([1, 2, 3], [6, 4, 2]) == pytest.approx(-1.0)
    assert pearson([1, 1, 1], [1, 2, 3]) is None   # zero variance


def test_fisher_ci_excludes_zero_for_strong_r():
    lo, hi = fisher_ci(0.9, 50)
    assert lo > 0 and hi > 0
    # weak r with small n should include zero
    lo2, hi2 = fisher_ci(0.1, 20)
    assert lo2 < 0 < hi2


def test_hit_rate_and_contrarian():
    sent = [1, 1, -1, -1]
    rets = [0.1, -0.1, -0.2, 0.2]   # agrees on 1st and 3rd -> 2/4
    assert hit_rate(sent, rets) == pytest.approx(0.5)
    assert hit_rate(sent, rets, contrarian=True) == pytest.approx(0.5)


def test_forward_return():
    dates = ["2026-11-10", "2026-11-11", "2026-11-12", "2026-11-13"]
    closes = [100.0, 110.0, 121.0, 120.0]
    # from 2026-11-10 (idx0) +1 day -> 110/100-1 = 0.10
    assert forward_return(dates, closes, "2026-11-10", 1) == pytest.approx(0.10)
    # horizon beyond range -> None
    assert forward_return(dates, closes, "2026-11-13", 1) is None


# ------------------------------- gate -------------------------------
def test_insufficient_sample_no_signal():
    sent = [0.1, -0.2, 0.3]
    rets = [0.01, -0.02, 0.03]
    ev = evaluate(sent, rets)
    assert ev.signal is False and ev.n < MIN_SAMPLE
    assert "no reliable signal" in ev.note


def test_strong_relationship_is_flagged():
    # deterministic strong positive relationship, n above threshold
    sent = [((i % 7) - 3) / 3 for i in range(60)]
    rets = [s * 0.05 for s in sent]      # returns proportional to sentiment
    ev = evaluate(sent, rets)
    assert ev.n == 60
    assert ev.r == pytest.approx(1.0, abs=1e-6)
    assert ev.signal is True and ev.ci[0] > 0


def test_no_relationship_not_flagged():
    # alternating sentiment, returns independent of it -> ~0 correlation
    sent = [1 if i % 2 == 0 else -1 for i in range(60)]
    rets = [0.01 if i % 3 == 0 else -0.01 for i in range(60)]
    ev = evaluate(sent, rets)
    assert ev.signal is False


# ------------------------- end-to-end on sparse DB -------------------------
def test_run_backtest_sparse_reports_no_signal(tmp_path, monkeypatch):
    path = str(tmp_path / "bt.db")
    monkeypatch.setenv("DB_PATH", path)
    db.init_db(path)
    with db.get_conn(path) as conn:
        db.upsert_source(conn, {"id": "nasdaq", "type": "rss", "url": None,
                                "kind": "news", "weight": 0.6, "enabled": True})
        for i in range(3):
            iid = db.upsert_item(conn, {"source_id": "nasdaq", "external_id": f"e{i}",
                "url": None, "author": None, "title": "t", "body": "b",
                "published_at": None, "fetched_at": f"2026-11-1{i}T12:00:00+00:00",
                "content_hash": f"h{i}", "source_sentiment": None})
            db.tag_item_tickers(conn, iid, ["NVDA"])
            db.insert_analysis(conn, {"item_id": iid, "model": "m", "analyzed_at": "t",
                "sentiment": 0.2, "topic": "macro", "claim_type": "opinion",
                "confidence": 0.8, "duplicate_of": None, "bot_suspect": 0})
            db.upsert_price(conn, {"symbol": "NVDA", "date": f"2026-11-1{i}",
                "open": 1, "high": 1, "low": 1, "close": 100.0 + i, "volume": 1})
    report = run_backtest(WL, path)
    assert report.any_signal is False
    assert all(r["signal"] is False for r in report.rows)
