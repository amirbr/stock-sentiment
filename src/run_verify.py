"""Entry point for claim verification (Phase 3).

    python -m src.run_verify

Steps: fetch earnings (yfinance) -> extract claims from analyzed items (LLM) ->
verify pending claims against prices + earnings. Prints a report.
"""
from __future__ import annotations

import sys

from . import db
from .config import db_path, load_settings, load_watchlist
from .collectors.earnings import fetch_earnings
from .pipeline.claims import extract_claims, verify_claims


def main() -> int:
    settings = load_settings()
    watchlist = load_watchlist()
    path = db_path()
    db.init_db(path)

    # 1) refresh earnings data (best effort)
    with db.get_conn(path) as conn:
        er = fetch_earnings(conn, watchlist)
    print(f"earnings rows upserted: {er['stored']}"
          + (f" | errors: {er['errors']}" if er["errors"] else ""))

    # 2) extract claims via the configured LLM provider
    from .llm.anthropic_provider import get_provider
    provider = get_provider((settings.llm or {}).get("per_item_provider", "ollama"), settings.llm)
    ex = extract_claims(provider, settings, watchlist, path)
    print(f"extraction: items={ex.items} claims={ex.claims} "
          f"empty={ex.empty_items} failed={ex.failed}")

    # 3) verify
    vf = verify_claims(path)
    print(f"verification: verified={vf.verified} contradicted={vf.contradicted} "
          f"pending={vf.pending} unverifiable={vf.unverifiable}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
