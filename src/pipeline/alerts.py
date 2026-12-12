"""Phase 4 alerts: sharp sentiment shifts and upcoming earnings.

Pure detectors over daily_summary + earnings_calendar; the web UI (Phase 5) and
optional email use these. No advice is produced — just factual notices.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from .. import db


@dataclass
class Alert:
    kind: str       # "sentiment_shift" | "upcoming_earnings"
    symbol: str
    message: str


def sentiment_shift_alerts(conn: sqlite3.Connection, day: str, threshold: float = 0.4) -> list[Alert]:
    out: list[Alert] = []
    rows = conn.execute(
        "SELECT symbol, weighted_sentiment, sentiment_change FROM daily_summary WHERE date = ?",
        (day,),
    ).fetchall()
    for r in rows:
        chg = r["sentiment_change"]
        if chg is not None and abs(chg) >= threshold:
            direction = "up" if chg > 0 else "down"
            out.append(Alert("sentiment_shift", r["symbol"],
                             f"{r['symbol']}: sentiment moved {direction} {chg:+.2f} "
                             f"to {r['weighted_sentiment']:+.2f}"))
    return out


def upcoming_earnings_alerts(conn: sqlite3.Connection, today: str, within_days: int = 5) -> list[Alert]:
    out: list[Alert] = []
    for r in db.upcoming_earnings(conn, today, within_days):
        out.append(Alert("upcoming_earnings", r["symbol"],
                         f"{r['symbol']}: earnings on {r['date']}"))
    return out


def detect_alerts(conn: sqlite3.Connection, day: str, today: str | None = None,
                  shift_threshold: float = 0.4, earnings_days: int = 5) -> list[Alert]:
    today = today or day
    return (sentiment_shift_alerts(conn, day, shift_threshold)
            + upcoming_earnings_alerts(conn, today, earnings_days))
