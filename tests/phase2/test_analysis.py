"""Phase 2 test gate: prefilter selection, JSON validation + retry, cache/dedup,
bot-flag passthrough, and the spend cap. Uses a fake provider — no Ollama."""
import pytest

from src import db
from src.config import Settings, Ticker, Watchlist
from src.llm.provider import LLMProvider, LLMResult
from src.llm.schema import ItemAnalysis
from src.pipeline.analyze import run_analyze
from src.pipeline.prefilter import is_relevant


WL = Watchlist(tickers=[
    Ticker(symbol="NVDA", names=["Nvidia"], keywords=["Blackwell"]),
    Ticker(symbol="TSLA", names=["Tesla"]),
])

VALID = {"tickers": ["NVDA"], "sentiment": -0.6, "topic": "earnings",
         "claim_type": "rumor", "confidence": 0.7,
         "key_claims": ["may miss estimates"], "bot_suspect": False}


def _settings(**llm):
    s = Settings()
    base = {"per_item_provider": "fake", "max_items_per_run": 200,
            "daily_usd_cap": 0, "monthly_usd_cap": 0}
    base.update(llm)
    s.llm = base
    return s


@pytest.fixture()
def path(tmp_path):
    p = str(tmp_path / "t.db")
    db.init_db(p)
    return p


def _seed_item(path, item_id_hint, title, body, chash, tags=("NVDA",)):
    with db.get_conn(path) as conn:
        rowid = db.upsert_item(conn, {
            "source_id": "s", "external_id": f"e{item_id_hint}", "url": None,
            "author": None, "title": title, "body": body, "published_at": None,
            "fetched_at": "t", "content_hash": chash, "source_sentiment": None,
        })
        if tags:
            db.tag_item_tickers(conn, rowid, list(tags))
        return rowid


# ---- fake providers ----
class FakeProvider(LLMProvider):
    name = "fake"; model = "v0"
    def __init__(self, data=VALID, cost=0.0, fail_times=0):
        self.data, self.cost, self.fail_times, self.calls = data, cost, fail_times, 0
    def analyze_item(self, title, body, symbols):
        self.calls += 1
        if self.calls <= self.fail_times:
            return LLMResult(data={"bad": "json"})  # fails validation
        return LLMResult(data=self.data, prompt_tokens=10, completion_tokens=5,
                         est_cost_usd=self.cost)


# ---------------------------- prefilter ----------------------------
def test_is_relevant():
    assert is_relevant("Nvidia soars", None, WL) is True
    assert is_relevant("New Blackwell GPU", None, WL) is True
    assert is_relevant("Oil prices rise", "nothing here", WL) is False


# ------------------------ happy path + schema ----------------------
def test_analyze_stores_valid_row(path):
    _seed_item(path, 1, "Nvidia news", "body", "h1")
    stats = run_analyze(provider=FakeProvider(), settings=_settings(), watchlist=WL, path=path)
    assert stats.analyzed == 1 and stats.failed == 0
    with db.get_conn(path) as conn:
        a = conn.execute("SELECT * FROM analysis WHERE item_id=1").fetchone()
    assert a["topic"] == "earnings" and a["claim_type"] == "rumor"
    assert a["sentiment"] == pytest.approx(-0.6)
    assert a["model"] == "fake:v0"


def test_invalid_json_twice_leaves_unanalyzed(path):
    _seed_item(path, 1, "Nvidia news", "body", "h1")
    stats = run_analyze(provider=FakeProvider(fail_times=5), settings=_settings(),
                        watchlist=WL, path=path)
    assert stats.analyzed == 0 and stats.failed == 1
    with db.get_conn(path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM analysis").fetchone()[0] == 0


def test_retry_once_then_succeeds(path):
    _seed_item(path, 1, "Nvidia news", "body", "h1")
    prov = FakeProvider(fail_times=1)   # first call bad, second good
    stats = run_analyze(provider=prov, settings=_settings(), watchlist=WL, path=path)
    assert stats.analyzed == 1 and prov.calls == 2


def test_schema_clamps_out_of_range():
    a = ItemAnalysis(tickers=["NVDA"], sentiment=-5, topic="macro",
                     claim_type="fact", confidence=9, key_claims=[], bot_suspect=False)
    assert a.sentiment == -1.0 and a.confidence == 1.0


# ------------------------- cache / dedup ---------------------------
def test_same_content_hash_is_cached_not_reanalyzed(path):
    _seed_item(path, 1, "Nvidia news", "body", "SAME")
    _seed_item(path, 2, "Nvidia news copy", "body", "SAME")
    prov = FakeProvider()
    stats = run_analyze(provider=prov, settings=_settings(), watchlist=WL, path=path)
    assert prov.calls == 1                 # LLM called once
    assert stats.analyzed == 1 and stats.cached == 1
    with db.get_conn(path) as conn:
        dup = conn.execute("SELECT duplicate_of, model FROM analysis WHERE item_id=2").fetchone()
    assert dup["duplicate_of"] == 1 and dup["model"].startswith("cache:")


# --------------------------- bot flag ------------------------------
def test_bot_suspect_passthrough(path):
    _seed_item(path, 1, "Nvidia moon", "body", "h1")
    data = {**VALID, "bot_suspect": True}
    stats = run_analyze(provider=FakeProvider(data=data), settings=_settings(),
                        watchlist=WL, path=path)
    assert stats.bot_flagged == 1
    with db.get_conn(path) as conn:
        assert conn.execute("SELECT bot_suspect FROM analysis WHERE item_id=1").fetchone()[0] == 1


# --------------------------- spend cap -----------------------------
def test_daily_spend_cap_stops_analysis(path):
    for i in range(5):
        _seed_item(path, i, f"Nvidia item {i}", "body", f"h{i}")
    # cost 0.5/item, cap 0.9 -> after ~1 item the accrued cost trips the cap
    prov = FakeProvider(cost=0.5)
    stats = run_analyze(provider=prov, settings=_settings(daily_usd_cap=0.9),
                        watchlist=WL, path=path)
    assert stats.stopped_reason == "daily spend cap reached"
    assert stats.analyzed < 5
