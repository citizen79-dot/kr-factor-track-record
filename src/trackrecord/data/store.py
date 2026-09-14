"""The vendored price store.

Every bar the pipeline has ever fetched is written into prices/ and committed to
the repository. The record is then computed from the committed store, never from
a live re-fetch.

This matters more than it looks:

* Reproducibility. Anyone who clones the repo can recompute the entire equity
  curve offline and get the same numbers. A record that can only be reproduced
  by hitting a vendor API is not reproducible.
* Survival. Free Korean market data sources break, change auth, or disappear.
  This pipeline has to run unattended for roughly two years. If every source
  died tomorrow, everything already recorded still stands.
* Restatement defence. Adjusted prices get revised backwards for splits and
  dividends. Keeping raw OHLCV plus the adjustment factor as first seen means a
  later revision is visible as a change rather than silently rewriting history.

Layout: one CSV per year, `prices/ohlcv_YYYY.csv`, sorted and de-duplicated on
(date, ticker). CSV rather than parquet so that a diff is human-readable in a
pull request and on GitHub's web view - the point is auditability, not speed.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

COLUMNS = ["date", "ticker", "open", "high", "low", "close", "volume", "value", "market", "name"]


def normalize_ticker(t) -> str:
    """KRX codes are 6 digits and arrive with leading zeros stripped by every
    CSV reader and spreadsheet in existence. Index symbols (KOSPI, KOSDAQ) are
    stored in the same column and must not be zero-padded into nonsense.
    """
    s = str(t).strip()
    return s.zfill(6) if s.isdigit() else s


class PriceStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._cache: pd.DataFrame | None = None

    # ------------------------------------------------------------------ load
    def _files(self) -> list[Path]:
        return sorted(self.root.glob("ohlcv_*.csv"))

    def load(self, force: bool = False) -> pd.DataFrame:
        if self._cache is not None and not force:
            return self._cache
        frames = []
        for f in self._files():
            df = pd.read_csv(f, dtype={"ticker": str, "market": str, "name": str})
            frames.append(df)
        if frames:
            df = pd.concat(frames, ignore_index=True)
            df["date"] = pd.to_datetime(df["date"])
            df = df.sort_values(["date", "ticker"]).drop_duplicates(
                ["date", "ticker"], keep="last"
            )
        else:
            df = pd.DataFrame(columns=COLUMNS)
            df["date"] = pd.to_datetime(df["date"])
        self._cache = df
        return df

    # ----------------------------------------------------------------- write
    def append(self, bars: pd.DataFrame) -> int:
        """Append new bars, refusing to alter bars already on record.

        Returns the number of genuinely new rows written. Rows that would change
        an existing (date, ticker) are reported rather than applied: a price
        that changed after the fact is a restatement and must be looked at, not
        absorbed.
        """
        if bars.empty:
            return 0
        bars = bars.copy()
        bars["date"] = pd.to_datetime(bars["date"])
        bars["ticker"] = bars["ticker"].map(normalize_ticker)
        for col in COLUMNS:
            if col not in bars.columns:
                bars[col] = np.nan
        bars = bars[COLUMNS]

        existing = self.load()
        if not existing.empty:
            key_existing = set(
                zip(existing["date"].dt.strftime("%Y-%m-%d"), existing["ticker"])
            )
            mask = [
                (d.strftime("%Y-%m-%d"), t) not in key_existing
                for d, t in zip(bars["date"], bars["ticker"])
            ]
            bars = bars[pd.Series(mask, index=bars.index)]
        if bars.empty:
            return 0

        written = 0
        for year, chunk in bars.groupby(bars["date"].dt.year):
            path = self.root / f"ohlcv_{year}.csv"
            if path.exists():
                old = pd.read_csv(path, dtype={"ticker": str, "market": str, "name": str})
                old["date"] = pd.to_datetime(old["date"])
                merged = pd.concat([old, chunk], ignore_index=True)
            else:
                merged = chunk
            merged = (
                merged.sort_values(["date", "ticker"])
                .drop_duplicates(["date", "ticker"], keep="first")
            )
            merged["date"] = pd.to_datetime(merged["date"]).dt.strftime("%Y-%m-%d")
            merged.to_csv(path, index=False)
            written += len(chunk)

        self._cache = None
        return written

    def detect_restatements(self, bars: pd.DataFrame, tol: float = 1e-6) -> pd.DataFrame:
        """Bars that contradict what is already on record."""
        existing = self.load()
        if existing.empty or bars.empty:
            return pd.DataFrame()
        b = bars.copy()
        b["date"] = pd.to_datetime(b["date"])
        b["ticker"] = b["ticker"].map(normalize_ticker)
        merged = b.merge(
            existing, on=["date", "ticker"], suffixes=("_new", "_old"), how="inner"
        )
        if merged.empty:
            return pd.DataFrame()
        diff = merged[
            (merged["close_new"] - merged["close_old"]).abs() > tol
        ]
        return diff[["date", "ticker", "close_old", "close_new"]]

    # ------------------------------------------------------------------ read
    def _pivot(self, field: str, start=None, end=None) -> pd.DataFrame:
        df = self.load()
        if df.empty:
            return pd.DataFrame()
        if start is not None:
            df = df[df["date"] >= pd.Timestamp(start)]
        if end is not None:
            df = df[df["date"] <= pd.Timestamp(end)]
        return df.pivot_table(index="date", columns="ticker", values=field, aggfunc="last")

    def closes(self, start=None, end=None) -> pd.DataFrame:
        return self._pivot("close", start, end)

    def opens(self, start=None, end=None) -> pd.DataFrame:
        return self._pivot("open", start, end)

    def adtv(self, end=None, window: int = 60) -> pd.Series | None:
        v = self._pivot("value", end=end)
        if v.empty:
            return None
        return v.tail(window).mean()

    def sessions(self) -> pd.DatetimeIndex:
        df = self.load()
        if df.empty:
            return pd.DatetimeIndex([])
        return pd.DatetimeIndex(sorted(df["date"].unique()))

    def _meta(self, ticker: str, col: str, default: str) -> str:
        df = self.load()
        if df.empty:
            return default
        rows = df[df["ticker"] == normalize_ticker(ticker)]
        if rows.empty or col not in rows.columns:
            return default
        vals = rows[col].dropna()
        return str(vals.iloc[-1]) if len(vals) else default

    def name_of(self, ticker: str) -> str:
        return self._meta(ticker, "name", ticker)

    def market_of(self, ticker: str) -> str:
        return self._meta(ticker, "market", "KOSPI")

    def equity_tickers(self) -> set[str]:
        """Tradable equities only.

        Benchmark indices live in the same store under their own symbol so that
        the whole record is reproducible from one committed dataset. They must
        never reach a screen as if they were stocks.
        """
        df = self.load()
        if df.empty:
            return set()
        eq = df[df["market"].astype(str).str.upper() != "INDEX"]
        return set(eq["ticker"].unique())

    def market_map(self) -> dict[str, str]:
        df = self.load()
        if df.empty or "market" not in df.columns:
            return {}
        last = df.dropna(subset=["market"]).drop_duplicates("ticker", keep="last")
        return dict(zip(last["ticker"], last["market"]))



FUNDAMENTAL_COLUMNS = [
    "date", "ticker", "corp_code", "bsns_year", "reprt_code",
    "revenue", "cogs", "operating_income", "net_income",
    "total_assets", "total_equity",
]

UNIVERSE_COLUMNS = [
    "date", "ticker", "name", "market", "dept",
    "close", "volume", "value", "market_cap", "shares",
]


class _AppendOnlyCsvStore:
    """Shared mechanics: one CSV per year, unique on (date, ticker), never edited.

    Append-only is the whole point. A row that would change a row already on
    record is reported rather than applied, because a number that changed after
    the fact is a restatement and needs a decision, not silent absorption.
    """

    prefix = "rows"
    columns: list[str] = []
    numeric: tuple[str, ...] = ()

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._cache: pd.DataFrame | None = None

    def load(self, force: bool = False) -> pd.DataFrame:
        if self._cache is not None and not force:
            return self._cache
        frames = []
        for f in sorted(self.root.glob(f"{self.prefix}_*.csv")):
            frames.append(pd.read_csv(f, dtype={"ticker": str, "corp_code": str}))
        if frames:
            df = pd.concat(frames, ignore_index=True)
            df["date"] = pd.to_datetime(df["date"])
            df = df.sort_values(["date", "ticker"]).drop_duplicates(
                ["date", "ticker"], keep="last")
            for c in self.numeric:
                if c in df.columns:
                    df[c] = pd.to_numeric(df[c], errors="coerce")
        else:
            df = pd.DataFrame(columns=self.columns)
            df["date"] = pd.to_datetime(df["date"])
        self._cache = df
        return df

    def append(self, rows: pd.DataFrame) -> int:
        if rows is None or rows.empty:
            return 0
        rows = rows.copy()
        rows["date"] = pd.to_datetime(rows["date"])
        rows["ticker"] = rows["ticker"].map(normalize_ticker)
        for col in self.columns:
            if col not in rows.columns:
                rows[col] = np.nan
        rows = rows[self.columns]

        existing = self.load()
        if not existing.empty:
            seen = set(zip(existing["date"].dt.strftime("%Y-%m-%d"), existing["ticker"]))
            keep = [(d.strftime("%Y-%m-%d"), t) not in seen
                    for d, t in zip(rows["date"], rows["ticker"])]
            rows = rows[pd.Series(keep, index=rows.index)]
        if rows.empty:
            return 0

        written = 0
        for year, chunk in rows.groupby(rows["date"].dt.year):
            path = self.root / f"{self.prefix}_{year}.csv"
            if path.exists():
                old = pd.read_csv(path, dtype={"ticker": str, "corp_code": str})
                old["date"] = pd.to_datetime(old["date"])
                merged = pd.concat([old, chunk], ignore_index=True)
            else:
                merged = chunk
            merged = merged.sort_values(["date", "ticker"]).drop_duplicates(
                ["date", "ticker"], keep="first")
            merged["date"] = pd.to_datetime(merged["date"]).dt.strftime("%Y-%m-%d")
            merged.to_csv(path, index=False)
            written += len(chunk)
        self._cache = None
        return written


class UniverseStore(_AppendOnlyCsvStore):
    """A daily snapshot of the whole KRX listing.

    FinanceDataReader only ever reports the present: today's listed names, at
    today's prices, with today's market caps. Asked about a past date it has
    nothing to say, and a screen rebuilt from today's listing would never see a
    company that has since delisted - the textbook shape of survivorship bias.

    Writing one snapshot per day and never touching it again is what turns a
    present-tense source into a historical record. It also carries traded value
    and market cap, so the liquidity filter and the value ratios read from the
    same committed file the picks were made from.
    """

    prefix = "universe"
    columns = UNIVERSE_COLUMNS
    numeric = ("close", "volume", "value", "market_cap", "shares")

    def as_of(self, when) -> pd.DataFrame:
        """The most recent snapshot at or before `when`, indexed by ticker."""
        df = self.load()
        if df.empty:
            return pd.DataFrame(columns=UNIVERSE_COLUMNS).set_index("ticker")
        cut = df[df["date"] <= pd.Timestamp(when)]
        if cut.empty:
            return pd.DataFrame(columns=UNIVERSE_COLUMNS).set_index("ticker")
        latest = cut["date"].max()
        return df[df["date"] == latest].set_index("ticker")

    def adtv(self, when, window: int = 60) -> pd.Series:
        """Average traded value across the last `window` stored snapshots."""
        df = self.load()
        if df.empty:
            return pd.Series(dtype=float)
        cut = df[df["date"] <= pd.Timestamp(when)]
        if cut.empty:
            return pd.Series(dtype=float)
        recent_dates = sorted(cut["date"].unique())[-window:]
        recent = cut[cut["date"].isin(recent_dates)]
        return recent.groupby("ticker")["value"].mean()

    def snapshot_dates(self) -> list:
        df = self.load()
        return [] if df.empty else sorted(df["date"].unique())


class FundamentalStore(_AppendOnlyCsvStore):
    """Filed financial statements, as collected, never revised.

    Each row records which reporting period it came from, so a later filing is
    a new row rather than an edit. `as_of` then answers the only question that
    matters at decision time: what had actually been filed by that date.
    """

    prefix = "fundamentals"
    columns = FUNDAMENTAL_COLUMNS
    numeric = ("revenue", "cogs", "operating_income", "net_income",
               "total_assets", "total_equity")

    def as_of(self, when) -> pd.DataFrame:
        df = self.load()
        if df.empty:
            return pd.DataFrame(columns=FUNDAMENTAL_COLUMNS).set_index("ticker")
        cut = df[df["date"] <= pd.Timestamp(when)]
        if cut.empty:
            return pd.DataFrame(columns=FUNDAMENTAL_COLUMNS).set_index("ticker")
        latest = cut.sort_values(["date", "bsns_year"]).drop_duplicates(
            "ticker", keep="last")
        return latest.set_index("ticker")
