"""Scheduler tests: cron trigger parsing + pipeline step isolation."""
import pytest

from src import scheduler
from src.config import Settings


def test_cron_triggers_parse_ny_times():
    s = Settings()
    s.schedule = {"timezone": "America/New_York", "runs": ["10:30", "15:00"],
                  "weekdays_only": True}
    trig = scheduler.cron_triggers(s)
    assert trig[0] == {"hour": 10, "minute": 30, "day_of_week": "mon-fri",
                       "timezone": "America/New_York"}
    assert trig[1]["hour"] == 15 and trig[1]["minute"] == 0


def test_cron_triggers_weekdays_flag():
    s = Settings()
    s.schedule = {"runs": ["09:00"], "weekdays_only": False}
    assert scheduler.cron_triggers(s)[0]["day_of_week"] == "*"


def test_run_pipeline_runs_all_steps(monkeypatch):
    calls = []
    monkeypatch.setattr(scheduler, "run_once", lambda: calls.append("collect") or [])
    monkeypatch.setattr(scheduler, "run_analyze",
                        lambda **kw: calls.append("analyze"))
    monkeypatch.setattr(scheduler, "fetch_earnings",
                        lambda conn, wl: calls.append("earnings"))
    monkeypatch.setattr(scheduler, "extract_claims",
                        lambda *a, **k: calls.append("extract"))
    monkeypatch.setattr(scheduler, "verify_claims", lambda *a, **k: calls.append("verify"))
    monkeypatch.setattr(scheduler, "aggregate_day", lambda *a, **k: calls.append("aggregate"))
    monkeypatch.setattr(scheduler, "generate_summaries", lambda *a, **k: calls.append("summary"))
    monkeypatch.setattr(scheduler, "_provider", lambda name, s: object())

    res = scheduler.run_pipeline()
    assert "collect" in calls and "analyze" in calls and "aggregate" in calls
    assert res.get("analyze") == "ok" and res.get("summary") == "ok"


def test_run_pipeline_isolates_a_failing_step(monkeypatch):
    def boom():
        raise RuntimeError("collector down")
    ran = []
    monkeypatch.setattr(scheduler, "run_once", boom)                 # fails
    monkeypatch.setattr(scheduler, "run_analyze", lambda **kw: ran.append("analyze"))
    monkeypatch.setattr(scheduler, "fetch_earnings", lambda conn, wl: None)
    monkeypatch.setattr(scheduler, "extract_claims", lambda *a, **k: None)
    monkeypatch.setattr(scheduler, "verify_claims", lambda *a, **k: None)
    monkeypatch.setattr(scheduler, "aggregate_day", lambda *a, **k: ran.append("aggregate"))
    monkeypatch.setattr(scheduler, "generate_summaries", lambda *a, **k: None)
    monkeypatch.setattr(scheduler, "_provider", lambda name, s: object())

    res = scheduler.run_pipeline()
    assert "collect_error" in res            # failure captured
    assert "analyze" in ran and "aggregate" in ran   # later steps still ran
