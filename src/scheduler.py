"""Twice-daily scheduler (Phase: ops).

Runs the full pipeline — collect -> analyze -> earnings/claims -> aggregate +
summary — at the configured New-York times (default 10:30 and 15:00 ET, i.e. ~1h
after open and ~1h before close), weekdays only. Each step is isolated so one
failure never aborts the rest.

    python -m src.scheduler          # start the blocking scheduler
    python -m src.scheduler --now    # run the pipeline once, immediately

A cron alternative is documented in the README.
"""
from __future__ import annotations

import sys
from datetime import date

from . import db
from .config import db_path, load_settings, load_watchlist
from .run_collect import run_once
from .pipeline.analyze import run_analyze
from .pipeline.claims import extract_claims, verify_claims
from .collectors.earnings import fetch_earnings
from .pipeline.aggregate import aggregate_day
from .pipeline.summary import generate_summaries


def _provider(name: str, settings):
    from .llm.anthropic_provider import get_provider
    return get_provider(name, settings.llm)


def run_pipeline() -> dict:
    """Run every stage, isolating failures. Returns a per-step result/err map."""
    settings = load_settings()
    watchlist = load_watchlist()
    path = db_path()
    llm = settings.llm or {}
    results: dict = {}

    # 1) collect
    try:
        results["collect"] = run_once()
    except Exception as exc:  # noqa: BLE001
        results["collect_error"] = f"{type(exc).__name__}: {exc}"

    # 2) analyze (local LLM)
    try:
        run_analyze(settings=settings, watchlist=watchlist, path=path)
        results["analyze"] = "ok"
    except Exception as exc:  # noqa: BLE001
        results["analyze_error"] = f"{type(exc).__name__}: {exc}"

    # 3) earnings + claim extraction/verification
    try:
        with db.get_conn(path) as conn:
            fetch_earnings(conn, watchlist)
        prov = _provider(llm.get("per_item_provider", "ollama"), settings)
        extract_claims(prov, settings, watchlist, path)
        verify_claims(path)
        results["claims"] = "ok"
    except Exception as exc:  # noqa: BLE001
        results["claims_error"] = f"{type(exc).__name__}: {exc}"

    # 4) aggregate + daily summary
    try:
        day = date.today().isoformat()
        aggregate_day(day, watchlist, path)
        try:
            sp = _provider(llm.get("summary_provider", "anthropic"), settings)
        except Exception:
            sp = None  # no key -> template fallback
        generate_summaries(sp, day, watchlist, path)
        results["summary"] = "ok"
    except Exception as exc:  # noqa: BLE001
        results["summary_error"] = f"{type(exc).__name__}: {exc}"

    return results


def cron_triggers(settings) -> list[dict]:
    """Build APScheduler CronTrigger kwargs from settings.schedule."""
    sch = settings.schedule or {}
    tz = sch.get("timezone", "America/New_York")
    runs = sch.get("runs", ["10:30", "15:00"])
    dow = "mon-fri" if sch.get("weekdays_only", True) else "*"
    out = []
    for t in runs:
        hh, mm = str(t).split(":")
        out.append({"hour": int(hh), "minute": int(mm), "day_of_week": dow, "timezone": tz})
    return out


def main() -> int:
    if "--now" in sys.argv:
        print("Running pipeline once...")
        print(run_pipeline())
        return 0

    from apscheduler.schedulers.blocking import BlockingScheduler
    from apscheduler.triggers.cron import CronTrigger

    settings = load_settings()
    scheduler = BlockingScheduler()
    for kw in cron_triggers(settings):
        scheduler.add_job(run_pipeline, CronTrigger(**kw), misfire_grace_time=3600)
        print(f"scheduled run at {kw['hour']:02d}:{kw['minute']:02d} "
              f"({kw['timezone']}, {kw['day_of_week']})")
    print("Scheduler started. Press Ctrl-C to stop.")
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        print("\nScheduler stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
