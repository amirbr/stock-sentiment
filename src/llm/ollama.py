"""Local LLM provider via Ollama's HTTP API (free, private).

Uses the /api/chat endpoint with format="json" and temperature 0 for stable,
parseable output. Cost is always $0; we still record token counts.
"""
from __future__ import annotations

import json

import httpx

from ..config import env
from .provider import (
    LLMProvider,
    LLMResult,
    SYSTEM_PROMPT,
    CLAIM_SYSTEM_PROMPT,
    build_user_prompt,
    build_claim_prompt,
)


class OllamaProvider(LLMProvider):
    name = "ollama"

    def __init__(self, model: str | None = None, host: str | None = None, timeout: float = 120):
        self.model = model or env("OLLAMA_MODEL") or "llama3.2:latest"
        self.host = (host or env("OLLAMA_HOST") or "http://localhost:11434").rstrip("/")
        self._client = httpx.Client(timeout=timeout)

    def _chat(self, system: str, user: str) -> LLMResult:
        resp = self._client.post(
            f"{self.host}/api/chat",
            json={
                "model": self.model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "stream": False,
                "format": "json",
                "options": {"temperature": 0},
            },
        )
        resp.raise_for_status()
        payload = resp.json()
        content = (payload.get("message") or {}).get("content", "")
        data = json.loads(content)  # may raise JSONDecodeError -> pipeline retries
        return LLMResult(
            data=data,
            prompt_tokens=int(payload.get("prompt_eval_count", 0) or 0),
            completion_tokens=int(payload.get("eval_count", 0) or 0),
            est_cost_usd=0.0,
        )

    def analyze_item(self, title: str, body: str, symbols: list[str]) -> LLMResult:
        return self._chat(SYSTEM_PROMPT, build_user_prompt(title, body, symbols))

    def extract_claims(self, title: str, body: str, symbols: list[str]) -> LLMResult:
        return self._chat(CLAIM_SYSTEM_PROMPT, build_claim_prompt(title, body, symbols))

    def summarize(self, prompt: str) -> LLMResult:
        resp = self._client.post(
            f"{self.host}/api/chat",
            json={
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
                "options": {"temperature": 0.3},
            },
        )
        resp.raise_for_status()
        payload = resp.json()
        return LLMResult(data={"text": (payload.get("message") or {}).get("content", "")},
                         prompt_tokens=int(payload.get("prompt_eval_count", 0) or 0),
                         completion_tokens=int(payload.get("eval_count", 0) or 0))
