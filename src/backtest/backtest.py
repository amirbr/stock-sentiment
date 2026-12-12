"""Phase 6: backtesting scaffold (deferred per spec until data accumulates).

Tests whether collected daily sentiment has any real relationship with LATER
price moves, for horizons of 1/3/5 trading days. It deliberately tests both
directions (sentiment could be contrarian) and compares by source kind
(analyst vs news vs community).

HONESTY GATE (spec): a signal is reported only if the sample is large enough
AND the 95% confidence interval for the correlation excludes zero. Otherwise the
result is "no reliable signal found" — and NO probability/forecast is produced.
This is why the rest of the system never shows a probability until this passes.

With only a little history the live run will correctly report insufficient data.
Pure-Python stats (no scipy) keep it dependency-light and deterministic.
"""
from __future__ import annotations

import bisect
import math
from collections import defaultdict
from dataclasses import dataclass, field

from .. import db
from ..config import Watchlist, db_path, load_watchlist

HORIZONS = (1, 3, 5)
KINDS = ("all", "analyst", "news", "community")
MIN_SAMPLE = 30           # below this we never claim a signal
TRAIN_FRAC = 0.7
CONF_Z = 1.96             # 95%


# ------------------------------- statistics -------------------------------
def pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 2:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx == 0 or syy == 0:
        return None
    return sxy / math.sqrt(sxx * syy)


def fisher_ci(r: float, n: int, z: float = CONF_Z) -> tuple[float, float] | None:
    """95% CI for a correlation via Fisher z-transform. Needs n > 3."""
    if n <= 3 or r is None:
        return None
    r = max(-0.999999, min(0.999999, r))  # clamp so atanh is finite at |r|==1
    zr = math.atanh(r)
    se = 1.0 / math.sqrt(n - 3)
    return (math.tanh(zr - z * se), math.tanh(zr + z * se))


def hit_rate(sent: list[float], rets: list[float], contrarian: bool = False) -> float | None:
    """Fraction of times the sign of sentiment matches (or, if contrarian,
    opposes) the sign of the subsequent return. Ignores zero-sign pairs."""
    hits = total = 0
    for s, r in zip(sent, rets):
        if s == 0 or r == 0:
            continue
        agree = (s > 0) == (r > 0)
        if contrarian:
            agree = not agree
        hits += 1 if agree else 0
        total += 1
    return (hits / total) if total else None


# ------------------------------- data assembly -------------------------------
def _weighted_mean(rows) -> float:
    num = den = 0.0
    for sent, conf, w in rows:
        weight = (w or 0.5) * (conf if conf is not None else 0.0)
        if weight <= 0:
            continue
        num += weight * (sent if sent is not None else 0.0)
        den += weight
    return (num / den) if den else 0.0


def sentiment_series(conn, symbol: str) -> dict[str, dict[str, float]]:
    """Daily weighted sentiment per kind (and 'all') for a symbol, keyed by date."""
    raw = conn.execute(
        """
        SELECT substr(i.fetched_at, 1, 10) AS d, s.kind AS kind,
               a.sentiment AS sentiment, a.confidence AS confidence,
               COALESCE(s.weight, 0.5) AS w
        FROM items i
        JOIN item_tickers it ON it.item_id = i.id AND it.symbol = ?
        JOIN analysis a ON a.item_id = i.id AND a.duplicate_of IS NULL
        LEFT JOIN sources s ON s.id = i.source_id
        WHERE i.fetched_at IS NOT NULL
        """,
        (symbol,),
    ).fetchall()

    buckets: dict[str, dict[str, list]] = {k: defaultdict(list) for k in KINDS}
    for row in raw:
        entry = (row["sentiment"], row["confidence"], row["w"])
        buckets["all"][row["d"]].append(entry)
        if row["kind"] in buckets:
            buckets[row["kind"]][row["d"]].append(entry)

    return {kind: {d: _weighted_mean(rows) for d, rows in days.items()}
            for kind, days in buckets.items()}


def price_series(conn, symbol: str) -> tuple[list[str], list[float]]:
    rows = conn.execute(
        "SELECT date, close FROM prices WHERE symbol=? AND close IS NOT NULL ORDER BY date ASC",
        (symbol,),
    ).fetchall()
    return [r["date"] for r in rows], [r["close"] for r in rows]


def forward_return(dates: list[str], closes: list[float], on: str, horizon: int) -> float | None:
    """Return from the last trading day on/before `on` to `horizon` days later."""
    if not dates:
        return None
    pos = bisect.bisect_right(dates, on) - 1   # last index with date <= on
    if pos < 0 or pos + horizon >= len(dates):
        return None
    c0, c1 = closes[pos], closes[pos + horizon]
    if not c0:
        return None
    return (c1 - c0) / c0


def build_pairs(sent_by_date: dict[str, float], dates, closes, horizon: int):
    sent, rets = [], []
    for d, s in sorted(sent_by_date.items()):
        fr = forward_return(dates, closes, d, horizon)
        if fr is None:
            continue
        sent.append(s)
        rets.append(fr)
    return sent, rets


# ------------------------------- evaluation -------------------------------
@dataclass
class Eval:
    n: int
    r: float | None = None
    ci: tuple[float, float] | None = None
    hit: float | None = None
    hit_contrarian: float | None = None
    signal: bool = False
    note: str = ""


def evaluate(sent: list[float], rets: list[float]) -> Eval:
    n = len(sent)
    if n < MIN_SAMPLE:
        return Eval(n=n, note=f"insufficient sample (n={n} < {MIN_SAMPLE}): no reliable signal found")
    r = pearson(sent, rets)
    ci = fisher_ci(r, n) if r is not None else None
    hit = hit_rate(sent, rets)
    hit_c = hit_rate(sent, rets, contrarian=True)
    # Signal only if the CI excludes zero (both bounds same sign).
    signal = bool(ci and (ci[0] > 0 or ci[1] < 0))
    note = ("signal: correlation CI excludes 0"
            if signal else "no reliable signal found (CI includes 0)")
    return Eval(n=n, r=r, ci=ci, hit=hit, hit_contrarian=hit_c, signal=signal, note=note)


def train_test_split(sent, rets, frac: float = TRAIN_FRAC):
    k = int(len(sent) * frac)
    return (sent[:k], rets[:k]), (sent[k:], rets[k:])


@dataclass
class Report:
    rows: list[dict] = field(default_factory=list)
    any_signal: bool = False


def run_backtest(watchlist: Watchlist | None = None, path: str | None = None) -> Report:
    watchlist = watchlist or load_watchlist()
    path = path or db_path()
    db.init_db(path)
    report = Report()
    with db.get_conn(path) as conn:
        for symbol in watchlist.symbols():
            series = sentiment_series(conn, symbol)
            dates, closes = price_series(conn, symbol)
            for kind in KINDS:
                by_date = series.get(kind, {})
                for h in HORIZONS:
                    sent, rets = build_pairs(by_date, dates, closes, h)
                    ev = evaluate(sent, rets)
                    report.rows.append({
                        "symbol": symbol, "kind": kind, "horizon": h,
                        "n": ev.n, "r": ev.r, "ci": ev.ci, "hit": ev.hit,
                        "hit_contrarian": ev.hit_contrarian,
                        "signal": ev.signal, "note": ev.note,
                    })
                    report.any_signal = report.any_signal or ev.signal
    return report
