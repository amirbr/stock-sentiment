"""Phase 3 test gate: claim status logic + the earnings-event acceptance.

The verifier is deterministic and tested against seeded prices/earnings. LLM
extraction is covered with a fake provider (no Ollama needed)."""
import pytest

from src import db
from src.config import Settings, Ticker, Watchlist
from src.llm.provider import LLMProvider, LLMResult
from src.pipeline.claims import extract_claims, verify_claims, verify_one


WL = Watchlist(tickers=[Ticker(symbol="NVDA", names=["Nvidia"])])


@pytest.fixture()
def path(tmp_path):
    p = str(tmp_path / "t.db")
    db.init_db(p)
    return p


def _item(path, ext="e1", fetched_at="2026-11-14T12:00:00+00:00"):
    with db.get_conn(path) as conn:
        iid = db.upsert_item(conn, {
            "source_id": "s", "external_id": ext, "url": None, "author": None,
            "title": "t", "body": "b", "published_at": None,
            "fetched_at": fetched_at, "content_hash": ext, "source_sentiment": None,
        })
        db.insert_analysis(conn, {"item_id": iid, "model": "m", "analyzed_at": "t",
                                  "sentiment": 0, "topic": "earnings", "claim_type": "fact",
                                  "confidence": 0.5, "duplicate_of": None, "bot_suspect": 0})
        return iid


def _claim(path, item_id, **kw):
    row = {"item_id": item_id, "symbol": "NVDA", "claim_text": "c", "status": "pending",
           "evidence": None, "checked_at": None, "category": "other", "direction": "none",
           "value": None, "horizon": "unknown", "event_date": None}
    row.update(kw)
    with db.get_conn(path) as conn:
        return db.insert_claim(conn, row)


def _price(path, date, close):
    with db.get_conn(path) as conn:
        db.upsert_price(conn, {"symbol": "NVDA", "date": date, "open": close, "high": close,
                               "low": close, "close": close, "volume": 1})


def _earnings(path, date, est, act):
    with db.get_conn(path) as conn:
        db.upsert_earnings_result(conn, {"symbol": "NVDA", "date": date, "period": None,
                                         "eps_estimate": est, "eps_actual": act,
                                         "surprise_pct": None})


# ------------------------- status logic -------------------------
def test_future_event_is_pending(path):
    iid = _item(path)
    _claim(path, iid, category="earnings", direction="beat", horizon="future",
           event_date="2099-01-01")
    stats = verify_claims(path, today="2026-11-14")
    assert stats.pending == 1


def test_price_below_level_verified_and_contradicted(path):
    iid = _item(path)
    _price(path, "2026-11-14", 160.0)
    c_ok = _claim(path, iid, category="price_move", direction="below", value=165.0,
                  horizon="past", event_date="2026-11-14")
    c_no = _claim(path, iid, category="price_move", direction="below", value=150.0,
                  horizon="past", event_date="2026-11-14")
    verify_claims(path, today="2026-11-15")
    with db.get_conn(path) as conn:
        st = {r["id"]: r["status"] for r in conn.execute("SELECT id, status FROM claims")}
    assert st[c_ok] == "verified"      # 160 < 165
    assert st[c_no] == "contradicted"  # 160 is not < 150


def test_price_direction_up_down(path):
    iid = _item(path)
    _price(path, "2026-11-13", 170.0)
    _price(path, "2026-11-14", 160.0)   # down day
    c_down = _claim(path, iid, category="price_move", direction="down", horizon="past",
                    event_date="2026-11-14")
    c_up = _claim(path, iid, category="price_move", direction="up", horizon="past",
                  event_date="2026-11-14")
    verify_claims(path, today="2026-11-15")
    with db.get_conn(path) as conn:
        st = {r["id"]: r["status"] for r in conn.execute("SELECT id, status FROM claims")}
    assert st[c_down] == "verified" and st[c_up] == "contradicted"


def test_no_data_is_unverifiable(path):
    iid = _item(path)
    _claim(path, iid, category="event", direction="none", horizon="past",
           claim_text="CEO resigned")
    verify_claims(path, today="2026-11-15")
    with db.get_conn(path) as conn:
        assert conn.execute("SELECT status FROM claims").fetchone()[0] == "unverifiable"


# ---------------- ACCEPTANCE: past earnings event ----------------
def test_past_earnings_claims_labeled_correctly(path):
    """A pre-earnings 'will beat' vs 'will miss' pair, verified after the event."""
    iid = _item(path)
    # Earnings happened 2026-11-10: actual 1.20 beat estimate 1.00.
    _earnings(path, "2026-11-10", est=1.00, act=1.20)
    c_beat = _claim(path, iid, category="earnings", direction="beat", horizon="past",
                    event_date="2026-11-10", claim_text="NVDA will beat")
    c_miss = _claim(path, iid, category="earnings", direction="miss", horizon="past",
                    event_date="2026-11-10", claim_text="NVDA will miss")
    verify_claims(path, today="2026-11-14")
    with db.get_conn(path) as conn:
        st = {r["id"]: r["status"] for r in conn.execute("SELECT id, status FROM claims")}
    assert st[c_beat] == "verified"       # actual 1.20 > est 1.00
    assert st[c_miss] == "contradicted"


def test_earnings_not_yet_reported_is_pending(path):
    iid = _item(path)
    _earnings(path, "2026-11-20", est=1.00, act=None)  # scheduled, no actual yet
    c = _claim(path, iid, category="earnings", direction="beat", horizon="past",
               event_date="2026-11-20")
    verify_claims(path, today="2026-11-21")
    with db.get_conn(path) as conn:
        assert conn.execute("SELECT status FROM claims WHERE id=?", (c,)).fetchone()[0] == "pending"


# ----------------------- extraction (fake LLM) -----------------------
class FakeExtractor(LLMProvider):
    name = "fake"; model = "v0"
    def __init__(self, claims): self.payload = {"claims": claims}; self.calls = 0
    def analyze_item(self, *a): raise NotImplementedError
    def extract_claims(self, title, body, symbols):
        self.calls += 1
        return LLMResult(data=self.payload)


def test_extraction_stores_claims_and_marks_empty(path):
    iid1 = _item(path, )  # has one claim
    # second item will yield no claims -> sentinel
    with db.get_conn(path) as conn:
        iid2 = db.upsert_item(conn, {"source_id": "s", "external_id": "x2", "url": None,
            "author": None, "title": "t2", "body": "b2", "published_at": None,
            "fetched_at": "2026-11-14T12:00:00+00:00", "content_hash": "x2",
            "source_sentiment": None})
        db.insert_analysis(conn, {"item_id": iid2, "model": "m", "analyzed_at": "t",
            "sentiment": 0, "topic": "other", "claim_type": "opinion", "confidence": 0.1,
            "duplicate_of": None, "bot_suspect": 0})

    # First extraction call returns a claim, then (for item 2) returns nothing.
    class Toggling(FakeExtractor):
        def extract_claims(self, title, body, symbols):
            self.calls += 1
            if title == "t2":
                return LLMResult(data={"claims": []})
            return LLMResult(data={"claims": [
                {"claim_text": "NVDA below 165", "symbol": "NVDA",
                 "category": "price_move", "direction": "below", "value": 165,
                 "horizon": "past", "event_date": "2026-11-14"}]})

    stats = extract_claims(Toggling([]), Settings(), WL, path)
    assert stats.claims == 1 and stats.empty_items == 1
    with db.get_conn(path) as conn:
        # item 2 has a sentinel 'unverifiable' row so it won't be re-extracted
        assert db.items_for_claim_extraction(conn, 10) == []
