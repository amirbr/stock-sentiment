"""Strict schema for the per-item LLM analysis output.

The model is asked for JSON; we validate it here. Invalid output triggers one
retry (handled by the pipeline); a second failure leaves the item unanalyzed.
"""
from __future__ import annotations

from typing import Literal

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
