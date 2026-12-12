"""Strict schema for the per-item LLM analysis output.

The model is asked for JSON; we validate it here. Invalid output triggers one
retry (handled by the pipeline); a second failure leaves the item unanalyzed.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

TOPICS = {"earnings", "management", "product", "regulation", "macro", "other"}
CLAIM_TYPES = {"fact", "opinion", "rumor"}


class ItemAnalysis(BaseModel):
    tickers: list[str] = Field(default_factory=list)
    sentiment: float
    topic: Literal["earnings", "management", "product", "regulation", "macro", "other"]
    claim_type: Literal["fact", "opinion", "rumor"]
    confidence: float
    key_claims: list[str] = Field(default_factory=list)
    bot_suspect: bool = False

    @field_validator("sentiment")
    @classmethod
    def _clamp_sentiment(cls, v: float) -> float:
        return max(-1.0, min(1.0, float(v)))

    @field_validator("confidence")
    @classmethod
    def _clamp_confidence(cls, v: float) -> float:
        return max(0.0, min(1.0, float(v)))

    @field_validator("tickers", "key_claims", mode="before")
    @classmethod
    def _coerce_list(cls, v):
        if v is None:
            return []
        if isinstance(v, str):
            return [v]
        return list(v)


# ---------------------------- Phase 3: claim extraction ----------------------------
class ClaimItem(BaseModel):
    claim_text: str
    symbol: str
    # price_move: a price change/level claim; earnings: beat/miss; guidance: forward
    # outlook; event: an announcement/fact; other: anything else.
    category: Literal["price_move", "earnings", "guidance", "event", "other"] = "other"
    # up/down/below/above for price_move; beat/miss for earnings; none otherwise.
    direction: Literal["up", "down", "below", "above", "beat", "miss", "none"] = "none"
    value: Optional[float] = None       # pct for up/down, price level for below/above
    horizon: Literal["past", "future", "unknown"] = "unknown"
    event_date: Optional[str] = None    # ISO date the claim refers to, if stated

    @field_validator("value", mode="before")
    @classmethod
    def _coerce_value(cls, v):
        if v in ("", None):
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None


class ClaimList(BaseModel):
    claims: list[ClaimItem] = Field(default_factory=list)
