"""Phase 2 per-item analysis pipeline.

For each prefiltered item:
  1. Cache / exact near-dup: if another item with the same content_hash is already
     analyzed, reuse its result and set duplicate_of (no LLM call).
  2. Otherwise call the LLM provider, asking for strict JSON; validate against
     ItemAnalysis; retry once on failure; if it still fails, leave the item
     unanalyzed and move on.
  3. Store the analysis, union any new tickers into item_tickers, carry the
     source-declared bot/sentiment signals, and log token usage + cost.

Cost controls: content_hash cache, per-run item cap, and a configurable
daily/monthly USD spend cap that stops analysis (collection is unaffected).
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta

from pydantic import ValidationError

from .. import db
from ..config import Settings, Watchlist, db_path, load_settings, load_watchlist
from ..collectors.base import TickerTagger
from ..llm.provider import LLMProvider, LLMResult
from ..llm.schema import ItemAnalysis


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class RunStats:
    analyzed: int = 0
    cached: int = 0
    failed: int = 0
    bot_flagged: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    est_cost_usd: float = 0.0
    stopped_reason: str | None = None
    notes: list[str] = field(default_factory=list)


def _validate(raw: dict) -> ItemAnalysis:
    return ItemAnalysis(**raw)


def _analyze_with_retry(provider: LLMProvider, title, body, symbols) -> tuple[ItemAnalysis, LLMResult]:
    """Call provider, validate; retry once on any error. Raises if both fail."""
    last_exc: Exception | None = None
    for _ in range(2):
        try:
            result = provider.analyze_item(title or "", body or "", symbols)
            return _validate(result.data), result
        except (ValidationError, ValueError, KeyError, TypeError) as exc:
            last_exc = exc
        except Exception as exc:  # transport / decode errors
            last_exc = exc
    raise last_exc or RuntimeError("analysis failed")


def run_analyze(
    provider: LLMProvider | None = None,
    settings: Settings | None = None,
    watchlist: Watchlist | None = None,
    path: str | None = None,
) -> RunStats:
    settings = settings or load_settings()
    watchlist = watchlist or load_watchlist()
    path = path or db_path()
    llm_cfg = settings.llm or {}

    if provider is None:
        from ..llm.anthropic_provider import get_provider
        provider = get_provider(llm_cfg.get("per_item_provider", "ollama"), llm_cfg)

    tagger = TickerTagger(watchlist)
    watch_symbols = watchlist.symbols()
    max_items = int(llm_cfg.get("max_items_per_run", 200))
    daily_cap = float(llm_cfg.get("daily_usd_cap", 0) or 0)
    monthly_cap = float(llm_cfg.get("monthly_usd_cap", 0) or 0)

    stats = RunStats()
    run_at = _now_iso()
    db.init_db(path)

    with db.get_conn(path) as conn:
        items = db.select_unanalyzed_items(conn, max_items)
        day_start = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        month_start = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()

        for it in items:
            item_id = it["id"]
            chash = it["content_hash"]

            # 1) cache / exact near-duplicate
            prior = db.find_analysis_by_content_hash(conn, chash, item_id)
            if prior is not None:
                db.insert_analysis(conn, {
                    "item_id": item_id,
                    "model": f"cache:{prior['model']}",
                    "analyzed_at": run_at,
                    "sentiment": prior["sentiment"],
                    "topic": prior["topic"],
                    "claim_type": prior["claim_type"],
                    "confidence": prior["confidence"],
                    "duplicate_of": prior["item_id"],
                    "bot_suspect": prior["bot_suspect"],
                })
                stats.cached += 1
                continue

            # 2) spend caps (relevant when a paid provider is configured).
            # Include this run's accrued cost, since its usage row is written at the end.
            if daily_cap and db.spend_since(conn, day_start) + stats.est_cost_usd >= daily_cap:
                stats.stopped_reason = "daily spend cap reached"
                break
            if monthly_cap and db.spend_since(conn, month_start) + stats.est_cost_usd >= monthly_cap:
                stats.stopped_reason = "monthly spend cap reached"
                break

            # 3) analyze
            try:
                analysis, result = _analyze_with_retry(
                    provider, it["title"], it["body"], watch_symbols
                )
            except Exception as exc:  # noqa: BLE001
                stats.failed += 1
                stats.notes.append(f"item {item_id}: {type(exc).__name__}")
                continue

            # Prefer a source-declared sentiment label as a bot/sanity signal only;
            # the stored numeric sentiment comes from the model.
            bot = 1 if analysis.bot_suspect else 0
            db.insert_analysis(conn, {
                "item_id": item_id,
                "model": f"{provider.name}:{provider.model}",
                "analyzed_at": run_at,
                "sentiment": analysis.sentiment,
                "topic": analysis.topic,
                "claim_type": analysis.claim_type,
                "confidence": analysis.confidence,
                "duplicate_of": None,
                "bot_suspect": bot,
            })
            # union any model-identified watchlist tickers into item_tickers
            new_syms = [s for s in analysis.tickers if s in watch_symbols]
            if new_syms:
                db.tag_item_tickers(conn, item_id, new_syms)

            stats.analyzed += 1
            stats.bot_flagged += bot
            stats.prompt_tokens += result.prompt_tokens
            stats.completion_tokens += result.completion_tokens
            stats.est_cost_usd += result.est_cost_usd
            conn.commit()

        # 4) log usage for this run
        db.insert_llm_usage(conn, {
            "run_at": run_at,
            "phase": "analyze",
            "model": f"{provider.name}:{provider.model}",
            "items": stats.analyzed,
            "prompt_tokens": stats.prompt_tokens,
            "completion_tokens": stats.completion_tokens,
            "est_cost_usd": round(stats.est_cost_usd, 6),
        })

    return stats
