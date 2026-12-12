"""Entry point for a per-item analysis run (Phase 2).

    python -m src.run_analyze

Prefilters tagged, unanalyzed items and runs them through the configured LLM
provider (local Ollama by default). Prints a report of what was analyzed,
cached, failed, flagged, plus token usage and estimated cost.
"""
from __future__ import annotations

import sys

from .pipeline.analyze import run_analyze


def _print_report(s) -> None:
    print("\n=== Analysis run ===")
    print(f"  analyzed:     {s.analyzed}")
    print(f"  cached (dup): {s.cached}")
    print(f"  failed:       {s.failed}")
    print(f"  bot_suspect:  {s.bot_flagged}")
    print(f"  tokens:       {s.prompt_tokens} in / {s.completion_tokens} out")
    print(f"  est. cost:    ${s.est_cost_usd:.4f}")
    if s.stopped_reason:
        print(f"  STOPPED:      {s.stopped_reason}")
    if s.notes:
        print(f"  notes:        {'; '.join(s.notes[:5])}"
              + (" ..." if len(s.notes) > 5 else ""))
    print()


def main() -> int:
    stats = run_analyze()
    _print_report(stats)
    return 0


if __name__ == "__main__":
    sys.exit(main())
