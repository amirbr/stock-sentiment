"""Pluggable LLM provider interface.

analyze_item() returns a raw dict (parsed JSON) plus token usage; the pipeline
validates the dict against ItemAnalysis. summarize() is used in Phase 4.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass
class LLMResult:
    data: dict                 # parsed JSON (unvalidated)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    est_cost_usd: float = 0.0


class LLMProvider(ABC):
    name: str = "base"
    model: str = ""

    @abstractmethod
    def analyze_item(self, title: str, body: str, symbols: list[str]) -> LLMResult:
        """Return parsed per-item analysis JSON + usage. May raise on transport
        or JSON-decode errors; the pipeline handles retry/fallback."""
        raise NotImplementedError

    def summarize(self, prompt: str) -> LLMResult:  # Phase 4
        raise NotImplementedError


SYSTEM_PROMPT = (
    "You are a precise financial-text analyzer. You classify a single item of "
    "text about one or more stocks. You never give investment advice and never "
    "predict prices. Output ONLY a JSON object, no prose, no markdown.\n\n"
    "Schema (all fields required):\n"
    "{\n"
    '  "tickers": [string],        // watchlist symbols the text is about\n'
    '  "sentiment": number,         // -1.0 (very negative) .. 1.0 (very positive)\n'
    '  "topic": string,             // one of: earnings, management, product, regulation, macro, other\n'
    '  "claim_type": string,        // one of: fact, opinion, rumor\n'
    '  "confidence": number,        // 0.0 .. 1.0\n'
    '  "key_claims": [string],      // short checkable factual claims, may be empty\n'
    '  "bot_suspect": boolean       // true if it reads like a bot / pump-and-dump\n'
    "}"
)


def build_user_prompt(title: str, body: str, symbols: list[str]) -> str:
    watch = ", ".join(symbols) if symbols else "(none)"
    text = f"TITLE: {title or '(none)'}\n\nBODY: {body or '(none)'}"
    return (
        f"Watchlist symbols: {watch}\n"
        f"Only use symbols from the watchlist in 'tickers'.\n\n"
        f"Analyze this item:\n{text}"
    )
