"""Anthropic provider (Phase 4 daily summaries; optional per-item fallback).

Reads ANTHROPIC_API_KEY from .env. Estimates cost from token usage so the
spending cap in the pipeline can enforce daily/monthly limits.
"""
from __future__ import annotations

import json

from ..config import env
from .provider import LLMProvider, LLMResult, SYSTEM_PROMPT, build_user_prompt

# Approximate USD per 1M tokens (input, output). Adjust as pricing changes.
PRICING = {
    "claude-haiku-5-5": (1.0, 5.0),
    "_default": (1.0, 5.0),
}


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self, model: str = "claude-haiku-5-5"):
        self.model = model
        self._client = None  # lazy

    def _get_client(self):
        if self._client is None:
            import anthropic  # lazy import
            key = env("ANTHROPIC_API_KEY")
            if not key:
                raise RuntimeError("ANTHROPIC_API_KEY not set in .env")
            self._client = anthropic.Anthropic(api_key=key)
        return self._client

    def _cost(self, pt: int, ct: int) -> float:
        inp, out = PRICING.get(self.model, PRICING["_default"])
        return (pt / 1_000_000) * inp + (ct / 1_000_000) * out

    def analyze_item(self, title: str, body: str, symbols: list[str]) -> LLMResult:
        client = self._get_client()
        msg = client.messages.create(
            model=self.model,
            max_tokens=512,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": build_user_prompt(title, body, symbols)}],
        )
        text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
        pt, ct = msg.usage.input_tokens, msg.usage.output_tokens
        return LLMResult(data=json.loads(text), prompt_tokens=pt,
                         completion_tokens=ct, est_cost_usd=self._cost(pt, ct))

    def summarize(self, prompt: str) -> LLMResult:
        client = self._get_client()
        msg = client.messages.create(
            model=self.model, max_tokens=1024,
            messages=[{"role": "user", "content": prompt}],
        )
        text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
        pt, ct = msg.usage.input_tokens, msg.usage.output_tokens
        return LLMResult(data={"text": text}, prompt_tokens=pt,
                         completion_tokens=ct, est_cost_usd=self._cost(pt, ct))


def get_provider(name: str, settings_llm: dict) -> LLMProvider:
    """Factory used by the pipeline to pick a provider by config name."""
    if name == "ollama":
        from .ollama import OllamaProvider
        return OllamaProvider(model=settings_llm.get("ollama_model"))
    if name == "anthropic":
        return AnthropicProvider(model=settings_llm.get("anthropic_summary_model", "claude-haiku-5-5"))
    raise ValueError(f"unknown LLM provider: {name}")
