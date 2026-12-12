"""Entry point for the Phase 6 backtest (deferred; meaningful only after months
of data accumulate).

    python -m src.run_backtest

Reports correlation, CI, hit rate, and sample size per ticker / source kind /
horizon, and whether any statistically meaningful signal exists. Until one does,
the system shows NO probability or forecast anywhere.
"""
from __future__ import annotations

import sys

from .backtest.backtest import run_backtest


def main() -> int:
    report = run_backtest()
    print(f"\n{'SYMBOL':<7}{'KIND':<10}{'H':>2}  {'N':>4}  {'r':>7}  {'95% CI':>18}  {'HIT':>5}  SIGNAL")
    print("-" * 78)
    for row in report.rows:
        r = "n/a" if row["r"] is None else f"{row['r']:+.3f}"
        ci = "n/a" if row["ci"] is None else f"[{row['ci'][0]:+.2f},{row['ci'][1]:+.2f}]"
        hit = "n/a" if row["hit"] is None else f"{row['hit']:.2f}"
        sig = "YES" if row["signal"] else "-"
        print(f"{row['symbol']:<7}{row['kind']:<10}{row['horizon']:>2}  {row['n']:>4}  "
              f"{r:>7}  {ci:>18}  {hit:>5}  {sig}")
    print("-" * 78)
    if report.any_signal:
        print("At least one statistically meaningful signal found — calibrated "
              "probabilities MAY now be added (see spec Phase 6).")
    else:
        print("No reliable signal found. The system will keep reporting sentiment "
              "as description only — no probabilities or forecasts.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
