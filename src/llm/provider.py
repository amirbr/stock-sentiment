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

    def extract_claims(self, title: str, body: str, symbols: list[str]) -> LLMResult:  # Phase 3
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


CLAIM_SYSTEM_PROMPT = (
    "You extract checkable FACTUAL claims about stocks from a text, for later "
    "verification against official data. Ignore pure opinion and advice. Output "
    "ONLY a JSON object, no prose.\n\n"
    "Schema:\n"
    "{\n"
    '  "claims": [\n'
    "    {\n"
    '      "claim_text": string,     // the specific claim, quoted or paraphrased\n'
    '      "symbol": string,          // one watchlist symbol the claim is about\n'
    '      "category": string,        // price_move | earnings | guidance | event | other\n'
    '      "direction": string,       // up|down|below|above (price_move), beat|miss (earnings), else none\n'
    '      "value": number|null,      // percent for up/down, price level for below/above, else null\n'
    '      "horizon": string,         // past (already happened) | future (not yet) | unknown\n'
    '      "event_date": string|null  // ISO date the claim refers to, if stated\n'
    "    }\n"
    "  ]\n"
    "}\n"
    "Return an empty list if there are no checkable factual claims."
)


def build_claim_prompt(title: str, body: str, symbols: list[str]) -> str:
    watch = ", ".join(symbols) if symbols else "(none)"
    text = f"TITLE: {title or '(none)'}\n\nBODY: {body or '(none)'}"
    return (
        f"Watchlist symbols: {watch}\n"
        f"Only extract claims about these symbols.\n\n"
        f"Extract checkable factual claims from this item:\n{text}"
    )
