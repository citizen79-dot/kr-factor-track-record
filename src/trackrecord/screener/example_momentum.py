"""Placeholder screener - 12-1 month momentum.

Exists so the pipeline can be run and tested end to end before the real bot is
plugged in. Replace it, do not build on it.

The 12-1 construction (skip the most recent month) is the standard academic
formulation; the skip is there because the last month tends to reverse.
"""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd

from .base import Candidate, Screener, ScreenerError, ScreenerOutput


class MomentumScreener(Screener):
    name = "example_momentum_12_1"
    version = "0.1.0"

    def __init__(self, price_store):
        self.store = price_store

    def run(self, as_of: date, config) -> ScreenerOutput:
        lookback_start = as_of - timedelta(days=420)
        closes = self.store.closes(start=lookback_start, end=as_of)
        if closes is None or closes.empty:
            raise ScreenerError(f"no price data available for {as_of}")

        # Only bars at or before the decision date. Belt and braces: the store
        # should already respect this, but a look-ahead bug here is invisible in
        # the output and fatal to the record.
        closes = closes.loc[closes.index <= pd.Timestamp(as_of)]

        skip_cutoff = pd.Timestamp(as_of) - pd.Timedelta(days=21)
        form_start = pd.Timestamp(as_of) - pd.Timedelta(days=365)

        window = closes.loc[(closes.index >= form_start)]
        if len(window) < 120:
            raise ScreenerError(
                f"insufficient history at {as_of}: {len(window)} sessions"
            )

        start_px = window.iloc[0]
        end_px = window.loc[window.index <= skip_cutoff]
        if end_px.empty:
            raise ScreenerError(f"no bars before skip cutoff at {as_of}")
        end_px = end_px.iloc[-1]

        mom = (end_px / start_px - 1.0).replace([np.inf, -np.inf], np.nan).dropna()

        # Benchmark indices share the price store with stocks; they are not
        # investable and must never be ranked alongside them.
        equities = self.store.equity_tickers()
        mom = mom[[t for t in mom.index if t in equities]]

        last_close = closes.iloc[-1]
        adtv = self.store.adtv(end=as_of, window=config.universe.get("adtv_window_days", 60))

        eligible = []
        for ticker, score in mom.items():
            px = last_close.get(ticker, np.nan)
            if not np.isfinite(px) or px < config.universe.get("min_price_krw", 0):
                continue
            if adtv is not None:
                v = adtv.get(ticker, np.nan)
                if not np.isfinite(v) or v < config.universe.get("min_adtv_krw", 0):
                    continue
            eligible.append((ticker, float(score), float(px)))

        if not eligible:
            raise ScreenerError(f"universe empty after filters at {as_of}")

        eligible.sort(key=lambda x: x[1], reverse=True)
        top = eligible[: config.portfolio.n_positions]

        candidates = [
            Candidate(
                ticker=t,
                name=self.store.name_of(t),
                score=s,
                market=self.store.market_of(t),
                ref_close=px,
                factors={"mom_12_1": round(s, 6)},
            )
            for t, s, px in top
        ]

        return ScreenerOutput(
            candidates=candidates,
            universe_size=len(eligible),
            universe_definition=(
                f"{'+'.join(config.universe.get('markets', []))}; "
                f"price >= {config.universe.get('min_price_krw')} KRW; "
                f"{config.universe.get('adtv_window_days')}d ADTV >= "
                f"{config.universe.get('min_adtv_krw'):,} KRW"
            ),
            data_vintage={
                "price_asof": closes.index[-1].strftime("%Y-%m-%d"),
                "n_sessions": int(len(closes)),
                "n_tickers": int(closes.shape[1]),
            },
            diagnostics={"formation_start": str(window.index[0].date())},
        )
