"""Cross-sectional composite of momentum, value and profitability.

Every parameter traces to published work or to plain convention. That is a
deliberate constraint and the point of the whole design: a reader cannot verify
that a threshold was not tuned, so the only durable answer is to use thresholds
that were never ours to tune.

  momentum       12-1 cumulative return              Jegadeesh & Titman (1993)
  value          book-to-price, earnings-to-price    Fama & French (1992)
  profitability  gross profits over total assets     Novy-Marx (2013)
  combination    equal-weighted factor ranks         Asness, Moskowitz & Pedersen (2013)

Profitability is the paper's own measure, not a stand-in. Exchange-published
summary ratios would have forced ROE, which Novy-Marx argues specifically
against; filed statements carry revenue and cost of sales, so gross profit is
computed directly.

Value ratios are built from filed equity and earnings over market cap rather
than from published PBR and PER. Same arithmetic for a profitable company, very
different for the rest: 1/PER explodes as earnings approach zero and flips sign
on a loss, while E/P passes smoothly through zero and leaves loss-makers at the
bottom of the ranking, which is where a value screen should put them.
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from .base import Candidate, Screener, ScreenerError, ScreenerOutput

# KRX administrative designations. A name carrying one is under review or
# suspended; including it would put the record in positions it could not
# realistically have traded out of.
EXCLUDED_DEPT_MARKERS = ("관리", "투자주의", "정리매매", "환기")


class FactorCompositeScreener(Screener):
    name = "kr_factor_composite"
    version = "0.2.0"

    def __init__(self, price_store, universe_store, fundamental_store):
        self.prices = price_store
        self.universe = universe_store
        self.fundamentals = fundamental_store

    # ------------------------------------------------------------------ main
    def run(self, as_of: date, config) -> ScreenerOutput:
        asof_ts = pd.Timestamp(as_of)
        uni_cfg = config.universe

        listing = self.universe.as_of(asof_ts)
        if listing.empty:
            raise ScreenerError(f"no universe snapshot at or before {as_of}")

        closes = self.prices.closes(end=asof_ts)
        if closes is None or closes.empty:
            raise ScreenerError(f"no price data at or before {as_of}")
        closes = closes.loc[closes.index <= asof_ts]

        min_hist = int(uni_cfg.get("min_history_sessions", 300))
        if len(closes) < min_hist:
            raise ScreenerError(
                f"only {len(closes)} sessions of price history at {as_of}, "
                f"need {min_hist}")

        fund = self.fundamentals.as_of(asof_ts)
        if fund.empty:
            raise ScreenerError(f"no fundamentals filed at or before {as_of}")

        # Guard the comparability requirement rather than trusting the
        # collector. Ranking a company's quarter against another's full year
        # would divide three months of revenue by a point-in-time balance sheet
        # for one and twelve months for the other - a silent failure that
        # produces no error and entirely plausible numbers.
        periods = set(fund.get("reprt_code", pd.Series(dtype=str)).dropna().astype(str))
        if len(periods) > 1:
            raise ScreenerError(
                f"fundamentals mix reporting periods {sorted(periods)} at {as_of}; "
                f"flow measures would not be comparable across the cross-section")

        eligible = self._eligible(listing, closes, uni_cfg, asof_ts)
        if len(eligible) < config.portfolio.n_positions:
            raise ScreenerError(
                f"only {len(eligible)} names clear the universe screen at {as_of}")

        marcap = pd.to_numeric(listing["market_cap"], errors="coerce").reindex(eligible)

        scores = pd.DataFrame(index=pd.Index(eligible, name="ticker"))
        scores["momentum"] = self._momentum(closes, eligible, config.raw["factors"]["momentum"])
        scores["value"] = self._value(fund, marcap, eligible)
        scores["profitability"] = self._profitability(fund, eligible)

        # A name must have every factor. Scoring on whatever happens to be
        # available would quietly favour the names with the best data coverage,
        # which is not a factor anyone intended to bet on.
        complete = scores.dropna()
        if len(complete) < config.portfolio.n_positions:
            raise ScreenerError(
                f"only {len(complete)} names have all three factors at {as_of} "
                f"(from {len(eligible)} eligible)")

        ranks = complete.rank(pct=True, ascending=True)
        composite = ranks.mean(axis=1).sort_values(ascending=False)
        chosen = composite.head(config.portfolio.n_positions)

        candidates = [
            Candidate(
                ticker=t,
                name=str(listing.at[t, "name"]) if t in listing.index else t,
                score=round(float(composite.loc[t]), 6),
                market=str(listing.at[t, "market"]) if t in listing.index else "KOSPI",
                ref_close=float(closes[t].iloc[-1]) if t in closes.columns else np.nan,
                factors={
                    "composite_pct": round(float(composite.loc[t]), 4),
                    **{f"{k}_pct": round(float(ranks.at[t, k]), 4) for k in ranks.columns},
                    **{f"{k}_raw": round(float(complete.at[t, k]), 6) for k in complete.columns},
                    "market_cap": float(marcap.get(t, np.nan)),
                },
            )
            for t in chosen.index
        ]

        return ScreenerOutput(
            candidates=candidates,
            universe_size=int(len(complete)),
            universe_definition=(
                f"{'+'.join(uni_cfg.get('markets', []))}; "
                f"close >= {uni_cfg.get('min_price_krw'):,} KRW; "
                f"{uni_cfg.get('adtv_window_days')}-snapshot ADTV >= "
                f"{uni_cfg.get('min_adtv_krw'):,} KRW; "
                f"KRX administrative designations excluded; "
                f"momentum + value + profitability all available"
            ),
            data_vintage={
                "price_asof": closes.index[-1].strftime("%Y-%m-%d"),
                "universe_asof": listing["date"].max().strftime("%Y-%m-%d")
                if "date" in listing.columns else str(as_of),
                "fundamentals_asof": fund["date"].max().strftime("%Y-%m-%d")
                if "date" in fund.columns and len(fund) else "unknown",
                "n_sessions": int(len(closes)),
                "n_listed": int(len(listing)),
                "n_eligible": int(len(eligible)),
                "n_scored": int(len(complete)),
                "statement_period": sorted(periods)[0] if periods else "unknown",
                "fiscal_years": sorted(
                    int(y) for y in pd.to_numeric(
                        fund.get("bsns_year"), errors="coerce").dropna().unique()
                ),
            },
            diagnostics={
                "factors": list(ranks.columns),
                "composite_top": round(float(chosen.iloc[0]), 4),
                "composite_cutoff": round(float(chosen.iloc[-1]), 4),
            },
        )

    # -------------------------------------------------------------- universe
    def _eligible(self, listing, closes, uni_cfg, asof_ts) -> list[str]:
        min_price = float(uni_cfg.get("min_price_krw", 0))
        min_adtv = float(uni_cfg.get("min_adtv_krw", 0))
        window = int(uni_cfg.get("adtv_window_days", 60))
        markets = set(uni_cfg.get("markets", []))

        adtv = self.universe.adtv(asof_ts, window=window)
        # Before enough daily snapshots have accumulated, fall back to traded
        # value from the price history. Stated rather than silently substituted.
        if adtv.empty or len(self.universe.snapshot_dates()) < window // 2:
            adtv = self.prices.adtv(end=asof_ts, window=window)
            adtv = adtv if adtv is not None else pd.Series(dtype=float)

        out = []
        for ticker, row in listing.iterrows():
            if markets and str(row.get("market")) not in markets:
                continue
            dept = str(row.get("dept") or "")
            if any(m in dept for m in EXCLUDED_DEPT_MARKERS):
                continue
            px = pd.to_numeric(row.get("close"), errors="coerce")
            if not np.isfinite(px) or px < min_price:
                continue
            v = adtv.get(ticker, np.nan)
            if not np.isfinite(v) or v < min_adtv:
                continue
            if ticker not in closes.columns:
                continue
            # A real formation window, not a recent listing padded with holes.
            if closes[ticker].tail(260).notna().sum() < 200:
                continue
            out.append(ticker)
        return out

    # --------------------------------------------------------------- factors
    def _momentum(self, closes, tickers, cfg) -> pd.Series:
        form_m = int(cfg.get("formation_months", 12))
        skip_m = int(cfg.get("skip_months", 1))
        end_ts = closes.index[-1]
        window = closes.loc[closes.index >= end_ts - pd.DateOffset(months=form_m), tickers]
        if window.empty:
            raise ScreenerError("empty momentum formation window")
        head = window.iloc[0]
        before_skip = window.loc[window.index <= end_ts - pd.DateOffset(months=skip_m)]
        if before_skip.empty:
            raise ScreenerError("no sessions before the momentum skip cutoff")
        return ((before_skip.iloc[-1] / head) - 1.0).replace([np.inf, -np.inf], np.nan)

    def _value(self, fund, marcap, tickers) -> pd.Series:
        equity = pd.to_numeric(fund.get("total_equity"), errors="coerce").reindex(tickers)
        earnings = pd.to_numeric(fund.get("net_income"), errors="coerce").reindex(tickers)
        mc = marcap.where(marcap > 0)

        book_to_price = (equity / mc).replace([np.inf, -np.inf], np.nan)
        earnings_to_price = (earnings / mc).replace([np.inf, -np.inf], np.nan)

        # Rank each measure before averaging, so the wider dispersion of one
        # cannot dominate the other.
        combined = pd.concat(
            [book_to_price.rank(pct=True), earnings_to_price.rank(pct=True)], axis=1
        ).mean(axis=1)
        combined[book_to_price.isna() | earnings_to_price.isna()] = np.nan
        return combined

    def _profitability(self, fund, tickers) -> pd.Series:
        revenue = pd.to_numeric(fund.get("revenue"), errors="coerce").reindex(tickers)
        cogs = pd.to_numeric(fund.get("cogs"), errors="coerce").reindex(tickers)
        assets = pd.to_numeric(fund.get("total_assets"), errors="coerce").reindex(tickers)
        assets = assets.where(assets > 0)
        return ((revenue - cogs) / assets).replace([np.inf, -np.inf], np.nan)
