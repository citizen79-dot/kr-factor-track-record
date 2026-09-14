"""Portfolio accounting.

Turns an append-only sequence of snapshots into a daily equity curve.

Design choices that a sceptical reader will check first, made explicit:

* Whole shares only. Korean equities do not trade fractionally, and pretending
  otherwise quietly flatters small portfolios. Residual cash is carried.
* Trades fill at the OPEN of the session after the decision date, never at the
  close the screen observed. The observed close was not a tradable price.
* Costs are charged on the traded notional at fill, per side, including the
  sell-side tax. Slippage is an explicit assumption, not a measurement.
* Rebalancing is a full reset to target weights on each snapshot's entry date.
  Turnover is therefore real and its cost is paid.
* A position whose price is missing on a required date is NOT silently skipped.
  It is recorded as a data gap and surfaced in the report, because silent gaps
  are how track records lie.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from typing import Iterable

import numpy as np
import pandas as pd


@dataclass
class Trade:
    trade_date: str
    ticker: str
    side: str                # BUY | SELL
    shares: int
    fill_price: float        # before costs
    effective_price: float   # after costs
    notional: float
    cost: float
    reason: str


@dataclass
class DataGap:
    trade_date: str
    ticker: str
    detail: str


@dataclass
class BacktestResult:
    equity: pd.Series              # daily total equity, KRW
    returns: pd.Series             # daily simple returns
    trades: list[Trade]
    gaps: list[DataGap]
    holdings: pd.DataFrame         # date x ticker, shares
    cash: pd.Series
    total_costs: float
    turnover: pd.Series            # per rebalance, one-way fraction of equity

    @property
    def n_gaps(self) -> int:
        return len(self.gaps)


def _next_session(sessions: pd.DatetimeIndex, after: pd.Timestamp) -> pd.Timestamp | None:
    """First trading session strictly after `after`."""
    idx = sessions.searchsorted(after, side="right")
    if idx >= len(sessions):
        return None
    return sessions[idx]


def run(
    snapshots: list[dict],
    opens: pd.DataFrame,
    closes: pd.DataFrame,
    costs,
    market_of: dict[str, str] | None = None,
    starting_capital: float = 100_000_000.0,
) -> BacktestResult:
    """Replay snapshots against realized prices.

    Parameters
    ----------
    snapshots : chronologically ordered snapshot dicts (as written to picks/).
    opens, closes : DataFrames indexed by trading date, columns are tickers.
    costs : trackrecord.config.Costs
    market_of : ticker -> "KOSPI" | "KOSDAQ", for the sell-side tax rate.
    """
    market_of = market_of or {}
    sessions = pd.DatetimeIndex(sorted(set(opens.index) & set(closes.index)))
    if len(sessions) == 0:
        raise ValueError("no overlapping sessions between opens and closes")

    tradable = [s for s in snapshots if s.get("status") == "OK" and s.get("picks")]

    # Map each snapshot to the session its trades actually fill on.
    plan: list[tuple[pd.Timestamp, dict]] = []
    for snap in tradable:
        decision = pd.Timestamp(snap["snapshot_id"])
        fill = _next_session(sessions, decision)
        if fill is None:
            # Decision made after the last session we have prices for: it is a
            # live pending signal, not part of the realized record.
            continue
        plan.append((fill, snap))
    plan.sort(key=lambda x: x[0])

    if not plan:
        empty = pd.Series(dtype=float)
        return BacktestResult(empty, empty, [], [], pd.DataFrame(), empty, 0.0, empty)

    start = plan[0][0]
    run_sessions = sessions[sessions >= start]

    cash = starting_capital
    shares: dict[str, int] = {}
    trades: list[Trade] = []
    gaps: list[DataGap] = []
    turnover_records: dict[pd.Timestamp, float] = {}
    total_costs = 0.0

    equity_rows: list[float] = []
    cash_rows: list[float] = []
    holdings_rows: list[dict[str, int]] = []

    plan_by_date: dict[pd.Timestamp, dict] = {d: s for d, s in plan}

    for day in run_sessions:
        day_str = day.strftime("%Y-%m-%d")

        if day in plan_by_date:
            snap = plan_by_date[day]
            target = _target_weights(snap)

            # Mark the book at this session's open to size the rebalance.
            open_px: dict[str, float] = {}
            for t in set(list(shares.keys()) + list(target.keys())):
                px = _price(opens, day, t)
                if px is None or not math.isfinite(px) or px <= 0:
                    if t in target:
                        gaps.append(
                            DataGap(day_str, t, "no open price on entry date; pick dropped")
                        )
                        target.pop(t, None)
                    if t in shares:
                        gaps.append(
                            DataGap(day_str, t, "no open price on exit date; position carried")
                        )
                    continue
                open_px[t] = px

            equity_at_open = cash + sum(
                shares.get(t, 0) * open_px[t] for t in shares if t in open_px
            )

            # Renormalize in case picks were dropped for missing prices.
            wsum = sum(target.values())
            if wsum > 0:
                target = {t: w / wsum for t, w in target.items()}

            traded_notional = 0.0

            # --- sells first, so the proceeds fund the buys -------------------
            for t in sorted(list(shares.keys())):
                if t not in open_px:
                    continue
                cur_shares = shares[t]
                tgt_value = target.get(t, 0.0) * equity_at_open
                tgt_shares = int(tgt_value // open_px[t]) if open_px[t] > 0 else 0
                delta = cur_shares - tgt_shares
                if delta <= 0:
                    continue
                px = open_px[t]
                bps = costs.exit_cost_bps(market_of.get(t, "KOSPI"))
                eff = px * (1.0 - bps / 10_000.0)
                proceeds = delta * eff
                cost = delta * px - proceeds
                cash += proceeds
                total_costs += cost
                traded_notional += delta * px
                shares[t] = cur_shares - delta
                if shares[t] == 0:
                    del shares[t]
                trades.append(
                    Trade(
                        day_str, t, "SELL", delta, px, eff, delta * px, cost,
                        "exit" if t not in target else "rebalance_down",
                    )
                )

            # --- then buys ----------------------------------------------------
            for t in sorted(target.keys()):
                if t not in open_px:
                    continue
                px = open_px[t]
                bps = costs.entry_cost_bps()
                eff = px * (1.0 + bps / 10_000.0)
                tgt_value = target[t] * equity_at_open
                cur_value = shares.get(t, 0) * px
                if tgt_value <= cur_value:
                    continue
                budget = min(tgt_value - cur_value, cash)
                add = int(budget // eff) if eff > 0 else 0
                if add <= 0:
                    continue
                outlay = add * eff
                cost = outlay - add * px
                cash -= outlay
                total_costs += cost
                traded_notional += add * px
                shares[t] = shares.get(t, 0) + add
                trades.append(
                    Trade(day_str, t, "BUY", add, px, eff, add * px, cost, "entry")
                )

            turnover_records[day] = (
                traded_notional / equity_at_open if equity_at_open > 0 else 0.0
            )

        # --- mark to market at the close -------------------------------------
        mark = 0.0
        for t, sh in shares.items():
            px = _price(closes, day, t)
            if px is None or not math.isfinite(px) or px <= 0:
                # Carry the last known close rather than dropping the position
                # to zero, and record that we did so.
                px = _last_known(closes, day, t)
                if px is None:
                    gaps.append(DataGap(day_str, t, "no close price and no prior close"))
                    px = 0.0
                else:
                    gaps.append(DataGap(day_str, t, "close missing; carried prior close"))
            mark += sh * px

        equity_rows.append(cash + mark)
        cash_rows.append(cash)
        holdings_rows.append(dict(shares))

    equity = pd.Series(equity_rows, index=run_sessions, name="equity")
    returns = equity.pct_change().fillna(0.0)
    returns.name = "return"
    holdings = pd.DataFrame(holdings_rows, index=run_sessions).fillna(0).astype(int)
    cash_series = pd.Series(cash_rows, index=run_sessions, name="cash")
    turnover = pd.Series(turnover_records, name="turnover").sort_index()

    return BacktestResult(
        equity=equity,
        returns=returns,
        trades=trades,
        gaps=gaps,
        holdings=holdings,
        cash=cash_series,
        total_costs=total_costs,
        turnover=turnover,
    )


def _target_weights(snap: dict) -> dict[str, float]:
    out: dict[str, float] = {}
    for p in snap.get("picks", []):
        if p.get("action", "BUY").upper() != "BUY":
            continue
        out[str(p["ticker"])] = float(p.get("weight", 0.0))
    total = sum(out.values())
    if total > 0:
        out = {k: v / total for k, v in out.items()}
    return out


def _price(frame: pd.DataFrame, day: pd.Timestamp, ticker: str) -> float | None:
    if ticker not in frame.columns or day not in frame.index:
        return None
    val = frame.at[day, ticker]
    if pd.isna(val):
        return None
    return float(val)


def _last_known(frame: pd.DataFrame, day: pd.Timestamp, ticker: str) -> float | None:
    if ticker not in frame.columns:
        return None
    s = frame.loc[frame.index <= day, ticker].dropna()
    return float(s.iloc[-1]) if len(s) else None
