"""Is the model any good? Pure functions over settled checkpoints and closed positions.

* Brier score and log loss, model vs the market-mid baseline (lower is better).
* Reliability diagram: predicted probability vs realized frequency, 10 bins, Wilson bands.
* Would-be trade P&L: equity curve after fees, hit rate, edge at entry vs realized,
  max drawdown, Sharpe on daily P&L.
* Significance: checkpoints that settle together are one observation, not many. The Brier
  difference (model − market) gets a 95% interval from a bootstrap over whole settlement times.
* A plain-English verdict that does not hide bad results, and does not call noise a result.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import numpy as np

EPS = 1e-6
#: Fewer independent settlement times than this and no verdict is given, whatever the interval says.
MIN_SETTLEMENTS = 20
BOOTSTRAP_RESAMPLES = 2000


def brier(probs: Sequence[float], outcomes: Sequence[int]) -> float | None:
    """Mean squared error of the forecast probability. 0 is perfect; 0.25 is a coin flip at 50%."""
    if not probs:
        return None
    return sum((p - y) ** 2 for p, y in zip(probs, outcomes, strict=True)) / len(probs)


def log_loss(probs: Sequence[float], outcomes: Sequence[int]) -> float | None:
    """Mean negative log likelihood, with probabilities clipped away from 0 and 1."""
    if not probs:
        return None
    total = 0.0
    for p, y in zip(probs, outcomes, strict=True):
        p = min(max(p, EPS), 1.0 - EPS)
        total -= math.log(p) if y else math.log(1.0 - p)
    return total / len(probs)


def wilson_interval(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval for a binomial proportion (well behaved at 0, 1 and small n)."""
    if n == 0:
        return 0.0, 1.0
    phat = successes / n
    denom = 1.0 + z * z / n
    centre = (phat + z * z / (2 * n)) / denom
    half = z * math.sqrt(phat * (1 - phat) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def reliability(probs: Sequence[float], outcomes: Sequence[int], bins: int = 10) -> list[dict[str, Any]]:
    """Reliability-diagram bins: mean predicted probability, realized frequency, Wilson band, count."""
    buckets: list[list[tuple[float, int]]] = [[] for _ in range(bins)]
    for p, y in zip(probs, outcomes, strict=True):
        buckets[min(bins - 1, max(0, int(p * bins)))].append((p, y))
    out = []
    for i, bucket in enumerate(buckets):
        n = len(bucket)
        wins = sum(y for _, y in bucket)
        lo, hi = wilson_interval(wins, n) if n else (None, None)
        out.append({
            "bin": i, "lo_edge": i / bins, "hi_edge": (i + 1) / bins, "n": n,
            "predicted": sum(p for p, _ in bucket) / n if n else None,
            "realized": wins / n if n else None, "ci_low": lo, "ci_high": hi,
        })
    return out


@dataclass(frozen=True)
class Scored:
    """One settled checkpoint, reduced to what scoring needs."""

    series: str
    minutes: float
    outcome: int
    p_lognormal: float
    p_student_t: float
    p_market: float | None
    asset: str = ""
    event: str = ""  # Kalshi event ticker
    close_ts: float = 0.0  # when the market settles

    @property
    def settlement(self) -> str | None:
        """Everything settling in the same minute rides on the same price move (BTC and ETH included)."""
        return f"{round(self.close_ts / 60) * 60:.0f}" if self.close_ts else (self.event or None)


MODELS = ("lognormal", "student_t", "market")


def _prob(row: Scored, model: str) -> float | None:
    return {"lognormal": row.p_lognormal, "student_t": row.p_student_t, "market": row.p_market}[model]


def score_group(rows: Sequence[Scored]) -> dict[str, Any]:
    """Brier / log loss for each model on the SAME rows (only those with a market mid)."""
    comparable = [r for r in rows if r.p_market is not None]
    outcomes = [r.outcome for r in comparable]
    result: dict[str, Any] = {"n": len(comparable), "n_all": len(rows), "yes_rate": sum(outcomes) / len(outcomes) if outcomes else None,
                              "events": len({r.event for r in comparable if r.event}),
                              "settlements": len(_clusters(comparable))}
    for model in MODELS:
        probs = [_prob(r, model) for r in comparable]
        result[model] = {"brier": brier(probs, outcomes), "log_loss": log_loss(probs, outcomes)}
    return result


def _clusters(rows: Sequence[Scored]) -> dict[str, list[Scored]]:
    """Rows grouped by settlement time. A row with no settlement information is its own group."""
    groups: dict[str, list[Scored]] = defaultdict(list)
    for i, row in enumerate(rows):
        groups[row.settlement or f"row-{i}"].append(row)
    return groups


def significance(rows: Sequence[Scored], model: str = "lognormal", *, resamples: int = BOOTSTRAP_RESAMPLES, seed: int = 20261128) -> dict[str, Any]:
    """Is the Brier difference (model − market) distinguishable from zero?

    Five checkpoints per market and many strikes per event all hang on one price path, so
    counting rows overstates the evidence. This is a paired cluster bootstrap: whole
    settlement times are resampled with replacement, keeping each one's model and market
    errors together, and the difference is recomputed each time (a ratio of sums, so big
    settlements weigh more). Negative means the model was better. The seed is fixed so the
    card does not flicker between refreshes.
    """
    comparable = [r for r in rows if r.p_market is not None]
    groups = _clusters(comparable)
    out: dict[str, Any] = {
        "n": len(comparable), "events": len({r.event for r in comparable if r.event}), "settlements": len(groups),
        "min_settlements": MIN_SETTLEMENTS, "enough": len(groups) >= MIN_SETTLEMENTS, "resamples": resamples,
        "diff": None, "ci_low": None, "ci_high": None, "significant": False,
    }
    if not comparable:
        return out
    sums = np.array([sum((_prob(r, model) - r.outcome) ** 2 - (r.p_market - r.outcome) ** 2 for r in g) for g in groups.values()])
    counts = np.array([len(g) for g in groups.values()], dtype=float)
    out["diff"] = float(sums.sum() / counts.sum())
    if len(groups) >= 2:
        rng = np.random.default_rng(seed)
        slices = []
        for _ in range(max(1, resamples // 250)):  # in slices, so memory stays small with thousands of settlements
            pick = rng.integers(0, len(groups), size=(250, len(groups)))
            slices.append(sums[pick].sum(axis=1) / counts[pick].sum(axis=1))
        stats = np.concatenate(slices)
        out["ci_low"], out["ci_high"] = (float(x) for x in np.percentile(stats, [2.5, 97.5]))
        out["significant"] = bool(out["enough"] and (out["ci_low"] > 0 or out["ci_high"] < 0))
    return out


def calibration_report(rows: Sequence[Scored], model: str = "lognormal") -> dict[str, Any]:
    comparable = [r for r in rows if r.p_market is not None]
    by_series: dict[str, list[Scored]] = defaultdict(list)
    by_minutes: dict[float, list[Scored]] = defaultdict(list)
    for r in rows:
        by_series[r.series].append(r)
        by_minutes[r.minutes].append(r)
    outcomes = [r.outcome for r in comparable]
    return {
        "model": model,
        "overall": score_group(rows),
        "significance": significance(rows, model),
        "by_series": {k: score_group(v) for k, v in sorted(by_series.items())},
        "by_minutes": {str(int(k) if float(k).is_integer() else k): score_group(v) for k, v in sorted(by_minutes.items(), reverse=True)},
        "reliability": {
            "model": reliability([_prob(r, model) for r in comparable], outcomes),
            "market": reliability([r.p_market for r in comparable], outcomes),
        },
    }


# --------------------------------------------------------------------------- trades


def max_drawdown(curve: Sequence[float]) -> float:
    """Largest peak-to-trough fall of a cumulative P&L curve (a positive number of dollars)."""
    peak = worst = 0.0
    for value in curve:
        peak = max(peak, value)
        worst = max(worst, peak - value)
    return worst


def sharpe_daily(daily_pnl: Sequence[float], periods_per_year: float = 365.0) -> float | None:
    """Annualized Sharpe ratio of daily P&L. None with fewer than two days or zero variance."""
    n = len(daily_pnl)
    if n < 2:
        return None
    mean = sum(daily_pnl) / n
    var = sum((x - mean) ** 2 for x in daily_pnl) / (n - 1)
    if var <= 0:
        return None
    return mean / math.sqrt(var) * math.sqrt(periods_per_year)


@dataclass(frozen=True)
class ClosedTrade:
    ts: float  # when it settled / closed
    pnl: float  # after fees
    cost: float  # dollars at risk (price × qty at entry)
    fees: float
    qty: float
    entry_edge: float | None  # model edge per contract at entry (after costs)
    won: bool | None
    series: str = ""
    symbol: str = ""


def trade_report(trades: Iterable[ClosedTrade], skips: dict[str, int] | None = None) -> dict[str, Any]:
    rows = sorted(trades, key=lambda t: t.ts)
    curve: list[dict[str, float]] = []
    total = 0.0
    daily: dict[str, float] = defaultdict(float)
    for t in rows:
        total += t.pnl
        curve.append({"ts": t.ts, "pnl": t.pnl, "equity": total})
        daily[datetime.fromtimestamp(t.ts, tz=UTC).strftime("%Y-%m-%d")] += t.pnl
    decided = [t for t in rows if t.won is not None]
    qty = sum(t.qty for t in rows)
    with_edge = [t for t in rows if t.entry_edge is not None and t.qty > 0]
    edge_qty = sum(t.qty for t in with_edge)
    return {
        "n": len(rows),
        "pnl": total,
        "fees": sum(t.fees for t in rows),
        "staked": sum(t.cost for t in rows),
        "hit_rate": sum(1 for t in decided if t.won) / len(decided) if decided else None,
        # both in dollars per contract, so they are directly comparable
        "avg_edge_at_entry": sum(t.entry_edge * t.qty for t in with_edge) / edge_qty if edge_qty else None,
        "avg_realized_per_contract": total / qty if qty else None,
        "return_on_stake": total / sum(t.cost for t in rows) if rows and sum(t.cost for t in rows) > 0 else None,
        "max_drawdown": max_drawdown([p["equity"] for p in curve]),
        "sharpe_daily": sharpe_daily(list(daily.values())),
        "days": len(daily),
        "daily": [{"day": d, "pnl": v} for d, v in sorted(daily.items())],
        "curve": curve,
        "skips": dict(sorted((skips or {}).items(), key=lambda kv: -kv[1])),
        "skipped_total": sum((skips or {}).values()),
    }


def verdict(calibration: dict[str, Any], trades: dict[str, Any], model: str = "lognormal") -> dict[str, str]:
    """Plain-English summary card. Says so when the model is worse than the market, and when nobody can tell yet.

    The claim "better" or "worse" is only made when the 95% interval of the Brier difference,
    resampled over whole settlement times, excludes zero and there are enough of them.
    """
    overall = calibration["overall"]
    n = overall["n"]
    names = {"lognormal": "lognormal model", "student_t": "Student-t model", "market": "market mid"}
    if n == 0:
        return {"tone": "neutral", "headline": "No settled markets yet.",
                "detail": "Leave the engine running. Hourly contracts settle on the hour and results appear here a few minutes later."}
    sig = calibration.get("significance") or significance([], model)
    b_model, b_market = overall[model]["brier"], overall["market"]["brier"]
    groups = sig["settlements"]
    times = f"{groups} settlement time{'s' if groups != 1 else ''}"
    checkpoints = f"{n} checkpoint{'s' if n != 1 else ''}"
    scores = f"Brier {b_model:.3f} vs {b_market:.3f}"
    interval = ""
    if sig["ci_low"] is not None:
        interval = f"Difference (model − market) {sig['diff']:+.3f}, 95% interval {sig['ci_low']:+.3f} to {sig['ci_high']:+.3f}"
    tone = "neutral"
    if not sig["enough"]:
        headline = f"Too early to judge: {times} so far, and at least {sig['min_settlements']} are needed."
        lead = "ahead of" if b_model < b_market - 0.0005 else "behind" if b_model > b_market + 0.0005 else "level with"
        detail = (f"So far the {names[model]} is {lead} the market ({scores}, lower is better) on {checkpoints}. Checkpoints that settle "
                  f"together rise and fall together, so they count as {groups} independent observation{'s' if groups != 1 else ''}, not {n}.")
    elif sig["significant"]:
        better = sig["diff"] < 0
        tone = "good" if better else "bad"
        headline = (f"Over {times} ({checkpoints}), the {names[model]} was {'better' if better else 'less'} calibrated than the market ({scores}).")
        detail = f"{interval}: it excludes zero, so this is unlikely to be chance."
    else:
        headline = f"Over {times} ({checkpoints}), the {names[model]} and the market cannot be told apart ({scores})."
        detail = f"{interval}: it includes zero, so the gap could be chance."
    if trades["n"] == 0:
        detail += " No would-be trades have settled yet."
    else:
        pnl = trades["pnl"]
        sign = "+" if pnl >= 0 else "−"
        detail += f" Simulated P&L after fees: {sign}${abs(pnl):,.2f} on {trades['n']} settled trade{'s' if trades['n'] != 1 else ''}"
        if trades["hit_rate"] is not None:
            detail += f" ({trades['hit_rate'] * 100:.0f}% won)"
        detail += "."
        # calibration and P&L pointing in different directions is a mixed result, not a verdict
        if (tone == "good" and pnl < 0) or (tone == "bad" and pnl > 0):
            tone = "neutral"
    return {"tone": tone, "headline": headline, "detail": detail}
