#!/usr/bin/env python3
"""Generate a synthetic price store so the pipeline can be exercised offline.

TEST FIXTURE ONLY. Never point this at prices/ in a live repository - synthetic
bars in the real store would silently corrupt the record.
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from trackrecord.data.store import (  # noqa: E402
    FundamentalStore, PriceStore, UniverseStore,
)


def make(out_dir: Path, n_tickers: int = 40, start="2024-01-02", end="2026-09-11", seed=7):
    rng = np.random.default_rng(seed)
    sessions = pd.bdate_range(start, end)
    tickers = [f"{i:06d}" for i in range(1, n_tickers + 1)]

    # A market factor plus idiosyncratic noise, with persistent per-name drift so
    # a momentum screen has something real to find.
    mkt = rng.normal(0.0003, 0.011, len(sessions))
    rows = []
    for j, t in enumerate(tickers):
        drift = rng.normal(0.0004, 0.0009)
        beta = rng.uniform(0.6, 1.4)
        idio = rng.normal(0, 0.016, len(sessions))
        r = drift + beta * mkt + idio
        close = 10000 * np.exp(np.cumsum(r))
        open_ = close * (1 + rng.normal(0, 0.004, len(sessions)))
        high = np.maximum(open_, close) * (1 + abs(rng.normal(0, 0.004, len(sessions))))
        low = np.minimum(open_, close) * (1 - abs(rng.normal(0, 0.004, len(sessions))))
        vol = rng.integers(50_000, 3_000_000, len(sessions))
        rows.append(
            pd.DataFrame({
                "date": sessions, "ticker": t,
                "open": np.round(open_), "high": np.round(high),
                "low": np.round(low), "close": np.round(close),
                "volume": vol, "value": np.round(close * vol),
                "market": "KOSPI" if j % 3 else "KOSDAQ",
                "name": f"TestCo{j + 1:02d}",
            })
        )

    # Benchmark stored as a ticker like any other, so the report path is the same.
    bench_close = 2500 * np.exp(np.cumsum(mkt))
    rows.append(
        pd.DataFrame({
            "date": sessions, "ticker": "KOSPI",
            "open": np.round(bench_close, 2), "high": np.round(bench_close, 2),
            "low": np.round(bench_close, 2), "close": np.round(bench_close, 2),
            "volume": 0, "value": 0, "market": "INDEX", "name": "KOSPI Index",
        })
    )

    bars = pd.concat(rows, ignore_index=True)
    store = PriceStore(out_dir)
    n = store.append(bars)

    # Daily universe snapshots: what the listing service would have said each
    # day. Carries market cap and traded value, as the real one does.
    uni_rows = []
    shares = {t: rng.integers(5_000_000, 800_000_000) for t in tickers}
    for j, t in enumerate(tickers):
        px = bars[bars["ticker"] == t].sort_values("date")
        uni_rows.append(pd.DataFrame({
            "date": px["date"].values, "ticker": t, "name": f"TestCo{j + 1:02d}",
            "market": "KOSPI" if j % 3 else "KOSDAQ", "dept": "",
            "close": px["close"].values, "volume": px["volume"].values,
            "value": px["value"].values,
            "market_cap": px["close"].values * shares[t], "shares": shares[t],
        }))
    ustore = UniverseStore(out_dir)
    u = ustore.append(pd.concat(uni_rows, ignore_index=True))

    # Filed statements, one per quarter, with a persistent per-name margin and
    # leverage so the value and profitability factors have real dispersion.
    fund_rows = []
    quarter_ends = (
        pd.Series(sessions).groupby([sessions.year, sessions.quarter]).max().tolist()
    )
    for j, t in enumerate(tickers):
        assets = float(rng.uniform(2e11, 4e12))
        equity_ratio = float(rng.uniform(0.25, 0.75))
        gross_margin = float(rng.uniform(0.05, 0.55))
        net_margin = float(rng.normal(0.06, 0.05))
        asset_turn = float(rng.uniform(0.4, 1.6))
        for d in quarter_ends:
            revenue = assets * asset_turn * (1 + 0.03 * rng.normal())
            fund_rows.append({
                "date": d, "ticker": t, "corp_code": f"{j + 1:08d}",
                "bsns_year": d.year, "reprt_code": "11011",
                "revenue": round(revenue),
                "cogs": round(revenue * (1 - gross_margin)),
                "operating_income": round(revenue * gross_margin * 0.4),
                "net_income": round(revenue * net_margin),
                "total_assets": round(assets),
                "total_equity": round(assets * equity_ratio),
            })
    fstore = FundamentalStore(out_dir)
    m = fstore.append(pd.DataFrame(fund_rows))
    return store, n, m, u


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else REPO_ROOT / ".fixture_prices"
    store, n, m, u = make(out)
    print(f"wrote {n} bars, {u} universe rows, {m} fundamental rows to {out}")
