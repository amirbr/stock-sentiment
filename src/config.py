"""Load and validate configuration from YAML files and the .env file.

Secrets come from the environment (.env); everything else from config/*.yaml.
Validation is intentionally light (pydantic) so a typo in a YAML file fails
loudly at startup instead of midway through a run.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Optional

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field

# Project root = parent of the src/ directory.
ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"

load_dotenv(ROOT / ".env")


# --------------------------- watchlist ---------------------------
class Ticker(BaseModel):
    symbol: str
    names: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)

    def match_terms(self) -> list[str]:
        """All lowercase strings that indicate this ticker is mentioned."""
        terms = [self.symbol] + self.names + self.keywords
        return [t.lower() for t in terms if t]


class Watchlist(BaseModel):
    tickers: list[Ticker]

    def symbols(self) -> list[str]:
        return [t.symbol for t in self.tickers]


# --------------------------- sources ---------------------------
class Source(BaseModel):
    id: str
    type: str                      # rss | reddit | sec | price | web_page
    kind: Optional[str] = None     # analyst | news | community | official
    weight: float = 0.5
    enabled: bool = True
    url: Optional[str] = None
    url_template: Optional[str] = None
    per_ticker: bool = False
    subreddits: list[str] = Field(default_factory=list)
    limit: int = 50


class SourcesConfig(BaseModel):
    sources: list[Source]

    def enabled(self) -> list[Source]:
        return [s for s in self.sources if s.enabled]


# --------------------------- settings ---------------------------
class HttpSettings(BaseModel):
    timeout_seconds: float = 20
    max_retries: int = 3
    backoff_base_seconds: float = 1.0
    rate_limit_per_host_seconds: float = 1.0
    user_agent: str = "stock-sentiment/0.1"


class CollectionSettings(BaseModel):
    zero_item_runs_before_flag: int = 3


class PriceSettings(BaseModel):
    lookback_days: int = 7


class Settings(BaseModel):
    http: HttpSettings = Field(default_factory=HttpSettings)
    collection: CollectionSettings = Field(default_factory=CollectionSettings)
    prices: PriceSettings = Field(default_factory=PriceSettings)
    # llm / schedule are passed through as plain dicts (used in later phases).
    llm: dict = Field(default_factory=dict)
    schedule: dict = Field(default_factory=dict)


# --------------------------- loaders ---------------------------
def _load_yaml(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


@lru_cache(maxsize=1)
def load_watchlist() -> Watchlist:
    return Watchlist(**_load_yaml(CONFIG_DIR / "watchlist.yaml"))


@lru_cache(maxsize=1)
def load_sources() -> SourcesConfig:
    return SourcesConfig(**_load_yaml(CONFIG_DIR / "sources.yaml"))


@lru_cache(maxsize=1)
def load_settings() -> Settings:
    return Settings(**_load_yaml(CONFIG_DIR / "settings.yaml"))


def env(name: str, default: str | None = None) -> str | None:
    return os.environ.get(name, default)


def db_path() -> str:
    return env("DB_PATH") or str(ROOT / "data" / "stock_sentiment.db")
