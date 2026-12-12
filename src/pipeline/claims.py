"""Phase 3: claim extraction + verification.

Extraction (LLM): pull checkable factual claims from analyzed items into the
`claims` table (status 'pending').

Verification (deterministic, testable): label each pending claim against data we
actually hold — prices and earnings. We only mark verified/contradicted when the
check is unambiguous; otherwise the claim is pending (future event not yet
resolved) or unverifiable (no automated check). This honesty is deliberate: the
spec forbids silent, misleading conclusions.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timezone

from pydantic import ValidationError

from .. import db
from ..config import Settings, Watchlist, db_path, load_settings, load_watchlist
from ..llm.provider import LLMProvider
from ..llm.schema import ClaimList


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _today() -> str:
    return date.today().isoformat()


def _item_ref_date(conn: sqlite3.Connection, item_id: int) -> str | None:
    row = conn.execute("SELECT fetched_at FROM items WHERE id = ?", (item_id,)).fetchone()
    if not row or not row["fetched_at"]:
        return None
    return str(row["fetched_at"])[:10]  # ISO date part


# ------------------------------- extraction -------------------------------
@dataclass
class ExtractStats:
    items: int = 0
    claims: int = 0
    empty_items: int = 0
    failed: int = 0
    notes: list[str] = field(default_factory=list)


def extract_claims(provider: LLMProvider, settings: Settings | None = None,
                   watchlist: Watchlist | None = None, path: str | None = None,
                   max_items: int | None = None) -> ExtractStats:
    settings = settings or load_settings()
    watchlist = watchlist or load_watchlist()
    path = path or db_path()
    symbols = set(watchlist.symbols())
    limit = max_items or int((settings.llm or {}).get("max_items_per_run", 200))

    stats = ExtractStats()
    db.init_db(path)
    with db.get_conn(path) as conn:
        for it in db.items_for_claim_extraction(conn, limit):
            stats.items += 1
            try:
                parsed = _extract_with_retry(provider, it["title"], it["body"],
                                             list(symbols))
            except Exception as exc:  # noqa: BLE001
                stats.failed += 1
                stats.notes.append(f"item {it['id']}: {type(exc).__name__}")
                continue

            kept = [c for c in parsed.claims if c.symbol in symbols]
            if not kept:
                # Sentinel marks the item processed so it is not re-extracted.
                db.insert_claim(conn, _claim_row(it["id"], symbol="", text="(no checkable claims)",
                                                 category="other", status="unverifiable"))
                stats.empty_items += 1
                continue
            for c in kept:
                db.insert_claim(conn, {
                    "item_id": it["id"], "symbol": c.symbol, "claim_text": c.claim_text,
                    "status": "pending", "evidence": None, "checked_at": None,
                    "category": c.category, "direction": c.direction,
                    "value": c.value, "horizon": c.horizon, "event_date": c.event_date,
                })
                stats.claims += 1
            conn.commit()
    return stats


def _extract_with_retry(provider: LLMProvider, title, body, symbols) -> ClaimList:
    last: Exception | None = None
    for _ in range(2):
        try:
            res = provider.extract_claims(title or "", body or "", symbols)
            return ClaimList(**res.data)
        except (ValidationError, ValueError, KeyError, TypeError) as exc:
            last = exc
        except Exception as exc:
            last = exc
    raise last or RuntimeError("extraction failed")


def _claim_row(item_id, symbol, text, category="other", status="pending"):
    return {"item_id": item_id, "symbol": symbol, "claim_text": text, "status": status,
            "evidence": None, "checked_at": None, "category": category,
            "direction": "none", "value": None, "horizon": "unknown", "event_date": None}


# ------------------------------- verification -------------------------------
def verify_one(conn: sqlite3.Connection, claim: sqlite3.Row, today: str) -> tuple[str, str]:
    """Pure status-logic for one claim. Returns (status, evidence)."""
    symbol = claim["symbol"]
    category = claim["category"]
    direction = claim["direction"]
    value = claim["value"]
    horizon = claim["horizon"]
    ev = claim["event_date"]
    ref = ev or _item_ref_date(conn, claim["item_id"])

    # 1) Future event -> not resolvable yet.
    if horizon == "future" or (ev and ev > today):
        return "pending", "refers to a future event"
    if not symbol:
        return "unverifiable", "no symbol on claim"

    # 2) Earnings beat/miss against reported EPS.
    if category == "earnings" and direction in ("beat", "miss"):
        er = db.nearest_earnings_result(conn, symbol, ref or today)
        if er is None:
            return "unverifiable", "no earnings data available"
        if er["eps_actual"] is None or er["eps_estimate"] is None:
            return "pending", "earnings not yet reported"
        beat = er["eps_actual"] > er["eps_estimate"]
        ok = (beat and direction == "beat") or (not beat and direction == "miss")
        txt = f"EPS actual {er['eps_actual']} vs est {er['eps_estimate']} on {er['date']}"
        return ("verified" if ok else "contradicted"), txt

    # 3) Price level crossing (below/above $X). Guard against a percent being
    #    mistaken for a price: the stated value must be a plausible price level.
    if category == "price_move" and direction in ("below", "above") and value is not None and ref:
        px = db.price_on_or_before(conn, symbol, ref)
        if px is None or px["close"] is None:
            return "unverifiable", "no price data"
        close = px["close"]
        if not (0.4 * close <= value <= 2.5 * close):
            return "unverifiable", f"stated value {value} is not a plausible price level vs {close:.2f}"
        crossed = close < value if direction == "below" else close > value
        return ("verified" if crossed else "contradicted"), f"close {close:.2f} on {px['date']} vs {value}"

    # 4) Daily price direction (up/down). Only safe for a genuine single-day move:
    #    reject cumulative/relative claims ("down 47% from its high") and
    #    magnitudes too large to be one day.
    if category == "price_move" and direction in ("up", "down") and ref:
        low = (claim["claim_text"] or "").lower()
        if any(w in low for w in _CUMULATIVE_WORDS):
            return "unverifiable", "cumulative/relative claim, not a single-day move"
        if value is not None and abs(value) > 25:
            return "unverifiable", "magnitude too large for a daily move; not auto-checkable"
        rows = db.last_two_closes(conn, symbol, ref)
        if len(rows) < 2 or not rows[0]["close"] or not rows[1]["close"]:
            return "unverifiable", "insufficient price data"
        ret = (rows[0]["close"] - rows[1]["close"]) / rows[1]["close"]
        ok = (ret > 0 and direction == "up") or (ret < 0 and direction == "down")
        return ("verified" if ok else "contradicted"), f"return {ret:+.2%} into {rows[0]['date']}"

    # 5) Nothing we can check automatically.
    return "unverifiable", "no automated check available for this claim type"


# Language that signals a cumulative / relative move rather than a single-day one.
_CUMULATIVE_WORDS = (
    "from its high", "from high", "its record", "record high", "record",
    "all-time", "all time", "52-week", "52 week", "year to date", "ytd",
    "from its record", "below its", "since", "this year", "this week",
    "grew to", "turned", "would be worth", "would have",
)


@dataclass
class VerifyStats:
    verified: int = 0
    contradicted: int = 0
    unverifiable: int = 0
    pending: int = 0


def verify_claims(path: str | None = None, today: str | None = None) -> VerifyStats:
    path = path or db_path()
    today = today or _today()
    checked_at = _now_iso()
    stats = VerifyStats()
    db.init_db(path)
    with db.get_conn(path) as conn:
        for claim in db.pending_claims(conn):
            status, evidence = verify_one(conn, claim, today)
            db.update_claim_status(conn, claim["id"], status, evidence, checked_at)
            setattr(stats, status, getattr(stats, status) + 1)
    return stats
