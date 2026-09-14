"""Performance statistics, reported with their own uncertainty.

The point of separating this module is that the honest version of a young track
record is mostly a statement about how little it proves. A Sharpe ratio computed
on four months of weekly rebalancing has a standard error wide enough to contain
both "excellent" and "worthless", and any reader worth impressing knows it. So
every headline figure here ships with the sample size and, where meaningful, a
confidence interval or t-statistic.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats

TRADING_DAYS = 252


@dataclass
class Stats:
    n_days: int
    n_rebalances: int
    start: str
    end: str
    total_return: float
    cagr: float
    ann_vol: float
    sharpe: float
    sharpe_stderr: float
    sharpe_ci95: tuple[float, float]
    max_drawdown: float
    max_dd_start: str
    max_dd_trough: str
    calmar: float
    best_day: float
    worst_day: float
    pct_positive_days: float

    # benchmark-relative
    bench_total_return: float | None = None
    excess_total: float | None = None
    ann_alpha: float | None = None
    alpha_tstat: float | None = None
    alpha_pvalue: float | None = None
    beta: float | None = None
    information_ratio: float | None = None
    tracking_error: float | None = None
    correlation: float | None = None

    # trade-level
    n_closed_positions: int | None = None
    hit_rate: float | None = None
    avg_win: float | None = None
    avg_loss: float | None = None
    payoff_ratio: float | None = None
    avg_turnover_per_rebalance: float | None = None
    total_cost_drag_bps: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _max_drawdown(equity: pd.Series) -> tuple[float, str, str]:
    running_max = equity.cummax()
    dd = equity / running_max - 1.0
    trough = dd.idxmin()
    if pd.isna(trough):
        return 0.0, "", ""
    peak = equity.loc[:trough].idxmax()
    return (
        float(dd.min()),
        pd.Timestamp(peak).strftime("%Y-%m-%d"),
        pd.Timestamp(trough).strftime("%Y-%m-%d"),
    )


def compute(
    equity: pd.Series,
    returns: pd.Series,
    benchmark_returns: pd.Series | None = None,
    n_rebalances: int = 0,
    risk_free_annual: float = 0.0,
    turnover: pd.Series | None = None,
    total_costs: float = 0.0,
) -> Stats:
    r = returns.dropna()
    n = len(r)
    if n < 2:
        raise ValueError("not enough observations to compute statistics")

    years = n / TRADING_DAYS
    total_return = float(equity.iloc[-1] / equity.iloc[0] - 1.0)
    cagr = float((1.0 + total_return) ** (1.0 / years) - 1.0) if years > 0 else float("nan")
    ann_vol = float(r.std(ddof=1) * np.sqrt(TRADING_DAYS))

    rf_daily = (1.0 + risk_free_annual) ** (1.0 / TRADING_DAYS) - 1.0
    excess = r - rf_daily
    sharpe = (
        float(excess.mean() / excess.std(ddof=1) * np.sqrt(TRADING_DAYS))
        if excess.std(ddof=1) > 0
        else float("nan")
    )
    # Lo (2002): SE(SR) ~= sqrt((1 + SR^2/2)/n) for iid returns, annualized.
    if np.isfinite(sharpe):
        sr_daily = sharpe / np.sqrt(TRADING_DAYS)
        se_daily = np.sqrt((1.0 + 0.5 * sr_daily**2) / n)
        se = float(se_daily * np.sqrt(TRADING_DAYS))
        ci = (sharpe - 1.96 * se, sharpe + 1.96 * se)
    else:
        se, ci = float("nan"), (float("nan"), float("nan"))

    mdd, dd_start, dd_trough = _max_drawdown(equity)

    s = Stats(
        n_days=n,
        n_rebalances=n_rebalances,
        start=pd.Timestamp(equity.index[0]).strftime("%Y-%m-%d"),
        end=pd.Timestamp(equity.index[-1]).strftime("%Y-%m-%d"),
        total_return=total_return,
        cagr=cagr,
        ann_vol=ann_vol,
        sharpe=sharpe,
        sharpe_stderr=se,
        sharpe_ci95=ci,
        max_drawdown=mdd,
        max_dd_start=dd_start,
        max_dd_trough=dd_trough,
        calmar=float(cagr / abs(mdd)) if mdd < 0 else float("nan"),
        best_day=float(r.max()),
        worst_day=float(r.min()),
        pct_positive_days=float((r > 0).mean()),
    )

    if benchmark_returns is not None:
        b = benchmark_returns.reindex(r.index).fillna(0.0)
        bench_total = float((1.0 + b).prod() - 1.0)
        s.bench_total_return = bench_total
        s.excess_total = total_return - bench_total

        # OLS of portfolio excess on benchmark excess: alpha with a t-stat, so a
        # reader can see whether the outperformance is distinguishable from luck.
        y = (r - rf_daily).values
        x = (b - rf_daily).values
        if len(y) > 2 and np.std(x) > 0:
            res = stats.linregress(x, y)
            s.beta = float(res.slope)
            s.ann_alpha = float(res.intercept * TRADING_DAYS)
            s.alpha_tstat = (
                float(res.intercept / res.intercept_stderr)
                if res.intercept_stderr > 0
                else float("nan")
            )
            s.alpha_pvalue = (
                float(2 * (1 - stats.t.cdf(abs(s.alpha_tstat), df=len(y) - 2)))
                if np.isfinite(s.alpha_tstat)
                else float("nan")
            )
            s.correlation = float(res.rvalue)

        active = r - b
        te = float(active.std(ddof=1) * np.sqrt(TRADING_DAYS))
        s.tracking_error = te
        s.information_ratio = (
            float(active.mean() * TRADING_DAYS / te) if te > 0 else float("nan")
        )

    if turnover is not None and len(turnover):
        s.avg_turnover_per_rebalance = float(turnover.mean())
    if total_costs and equity.iloc[0]:
        s.total_cost_drag_bps = float(total_costs / equity.iloc[0] * 10_000.0)

    return s


def closed_position_stats(trades: list) -> dict[str, float]:
    """Per-position P&L using average-cost matching of BUYs to SELLs."""
    books: dict[str, list[tuple[int, float]]] = {}
    realized: list[float] = []

    for t in sorted(trades, key=lambda x: (x.trade_date, x.ticker)):
        lots = books.setdefault(t.ticker, [])
        if t.side == "BUY":
            lots.append((t.shares, t.effective_price))
        else:
            remaining = t.shares
            while remaining > 0 and lots:
                lot_shares, lot_px = lots[0]
                used = min(lot_shares, remaining)
                if lot_px > 0:
                    realized.append(t.effective_price / lot_px - 1.0)
                remaining -= used
                if used == lot_shares:
                    lots.pop(0)
                else:
                    lots[0] = (lot_shares - used, lot_px)

    if not realized:
        return {}
    arr = np.array(realized)
    wins, losses = arr[arr > 0], arr[arr <= 0]
    return {
        "n_closed_positions": int(len(arr)),
        "hit_rate": float((arr > 0).mean()),
        "avg_win": float(wins.mean()) if len(wins) else 0.0,
        "avg_loss": float(losses.mean()) if len(losses) else 0.0,
        "payoff_ratio": (
            float(wins.mean() / abs(losses.mean()))
            if len(wins) and len(losses) and losses.mean() != 0
            else float("nan")
        ),
    }


def interpretation(s: Stats) -> str:
    """A plain-language caveat sized to the actual sample.

    Printed at the top of the public report. It is there to stop the record from
    overclaiming before a reader has to do it for us.
    """
    months = s.n_days / 21.0
    lines = []
    if months < 6:
        lines.append(
            f"This record is {months:.1f} months long ({s.n_days} trading days, "
            f"{s.n_rebalances} rebalances). At this length, almost no performance "
            f"figure below is statistically distinguishable from luck. It is "
            f"published to establish a start date, not to make a claim."
        )
    elif months < 24:
        lines.append(
            f"This record covers {months:.1f} months ({s.n_days} trading days). "
            f"That is long enough to show the process runs as specified, and far "
            f"too short to establish skill."
        )
    else:
        lines.append(
            f"This record covers {months / 12:.1f} years ({s.n_days} trading days)."
        )

    if s.alpha_tstat is not None and np.isfinite(s.alpha_tstat):
        verdict = (
            "not statistically significant"
            if abs(s.alpha_tstat) < 2
            else "significant at the 5% level, on this sample and this sample only"
        )
        lines.append(
            f"Annualized alpha vs the benchmark is {s.ann_alpha:+.2%} with a "
            f"t-statistic of {s.alpha_tstat:.2f} - {verdict}."
        )
    if np.isfinite(s.sharpe_stderr):
        lines.append(
            f"Sharpe is {s.sharpe:.2f}, with a 95% confidence interval of "
            f"[{s.sharpe_ci95[0]:.2f}, {s.sharpe_ci95[1]:.2f}]."
        )
    return " ".join(lines)
