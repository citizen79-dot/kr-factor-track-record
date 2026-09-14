#!/usr/bin/env python3
"""Refresh the vendored price store up to a given date.

Run before signal generation. Fetches only what is missing, appends it to
prices/, and refuses to alter bars already on record.

The universe is re-enumerated on each run and cached, because KRX listings
change: new listings appear, delistings vanish. Vendoring the universe as it was
on each date is what stops the record from quietly acquiring survivorship bias
the first time a holding is delisted.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

import pandas as pd  # noqa: E402

from trackrecord.config import load_config  # noqa: E402
from trackrecord.data.providers import PROVIDERS, ProviderError, fetch_with_fallback  # noqa: E402
from trackrecord.data.store import FundamentalStore, PriceStore  # noqa: E402

UNIVERSE_DIR = REPO_ROOT / "prices" / "universe"


def refresh_universe(config, as_of: date) -> pd.DataFrame:
    """Snapshot the tradable universe as of today, and keep every snapshot."""
    UNIVERSE_DIR.mkdir(parents=True, exist_ok=True)
    out = UNIVERSE_DIR / f"{as_of.isoformat()}.csv"
    if out.exists():
        return pd.read_csv(out, dtype=str)

    markets = config.universe.get("markets", ["KOSPI"])
    last_error = None
    for pname in config.providers:
        cls = PROVIDERS.get(pname)
        if cls is None:
            continue
        p = cls()
        if not p.available():
            continue
        try:
            uni = p.universe(as_of, markets)
            uni.to_csv(out, index=False)
            print(f"universe: {len(uni)} names from {pname} -> {out.name}")
            return uni
        except Exception as exc:
            last_error = f"{pname}: {type(exc).__name__}: {str(exc)[:200]}"

    # Fall back to the most recent stored universe. Stale membership is a known,
    # bounded error; no universe at all is a failed run.
    prior = sorted(UNIVERSE_DIR.glob("*.csv"))
    if prior:
        print(f"universe: live fetch failed ({last_error}); reusing {prior[-1].name}",
              file=sys.stderr)
        return pd.read_csv(prior[-1], dtype=str)
    raise ProviderError(f"no universe available and none cached: {last_error}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--through", default=date.today().isoformat())
    ap.add_argument("--history-days", type=int, default=500,
                    help="how far back to reach on a cold start")
    ap.add_argument("--config", default=None)
    args = ap.parse_args()

    through = datetime.strptime(args.through, "%Y-%m-%d").date()
    config = load_config(args.config)
    store = PriceStore(REPO_ROOT / "prices")

    uni = refresh_universe(config, through)
    tickers = sorted(set(uni["ticker"].astype(str)))

    sessions = store.sessions()
    if len(sessions):
        start = sessions[-1].date() - timedelta(days=5)
    else:
        start = through - timedelta(days=args.history_days)
        print(f"cold start: reaching back to {start}")

    bars, provider, errors = fetch_with_fallback(config.providers, tickers, start, through)

    # Attach names and markets from the universe snapshot.
    meta = uni.drop_duplicates("ticker").set_index("ticker")
    bars["name"] = bars["ticker"].map(meta.get("name", pd.Series(dtype=str)))
    bars["market"] = bars["ticker"].map(meta.get("market", pd.Series(dtype=str)))

    restated = store.detect_restatements(bars)
    if not restated.empty:
        # Do not absorb silently: a changed historical price is either a
        # corporate action or a vendor error, and both need a human decision.
        path = REPO_ROOT / "reports" / "restatements.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            for _, row in restated.iterrows():
                fh.write(json.dumps({
                    "detected_at": datetime.now().isoformat(timespec="seconds"),
                    "date": str(row["date"])[:10], "ticker": row["ticker"],
                    "on_record": float(row["close_old"]), "vendor_now": float(row["close_new"]),
                }, ensure_ascii=False) + "\n")
        print(f"::warning::{len(restated)} historical price(s) differ from the record; "
              f"logged to reports/restatements.log and NOT applied")

    added = store.append(bars)
    print(f"prices: +{added} bars from {provider}"
          + (f" (others failed: {'; '.join(errors)})" if errors else ""))

    # Benchmark series, stored like any other symbol.
    _fetch_benchmark(config, store, start, through)

    if config.raw.get("data", {}).get("vendor_fundamentals", False):
        _fetch_fundamentals(config, through)
    return 0


def _fetch_fundamentals(config, as_of: date):
    """One published snapshot of fundamentals per run, appended and never revised."""
    from trackrecord.data.providers import PykrxProvider

    fstore = FundamentalStore(REPO_ROOT / "prices")
    p = PykrxProvider()
    if not p.available():
        print("::warning::pykrx unavailable; fundamentals not collected", file=sys.stderr)
        return
    try:
        rows = p.fundamentals(as_of, config.universe.get("markets", ["KOSPI"]))
        n = fstore.append(rows)
        print(f"fundamentals: +{n} rows for {as_of}")
    except Exception as exc:
        # Losing a day of fundamentals degrades the value and profitability
        # factors on the next rebalance; it must not take down the price fetch.
        print(f"::warning::fundamentals fetch failed: {type(exc).__name__}: "
              f"{str(exc)[:200]}", file=sys.stderr)


def _fetch_benchmark(config, store, start, through):
    try:
        import yfinance as yf
    except Exception:
        print("benchmark: yfinance unavailable; skipped", file=sys.stderr)
        return
    symbols = {"KOSPI": "^KS11", "KOSDAQ": "^KQ11"}
    sym = symbols.get(config.benchmark_primary)
    if sym is None:
        return
    try:
        df = yf.download(sym, start=str(start), end=str(through + timedelta(days=1)),
                         progress=False, auto_adjust=False)
        if df is None or df.empty:
            raise RuntimeError("empty")
        df = df.reset_index()
        df.columns = [c[0] if isinstance(c, tuple) else c for c in df.columns]
        bars = pd.DataFrame({
            "date": df["Date"], "ticker": config.benchmark_primary,
            "open": df["Open"], "high": df["High"], "low": df["Low"],
            "close": df["Close"], "volume": 0, "value": 0,
            "market": "INDEX", "name": f"{config.benchmark_primary} Index",
        })
        n = store.append(bars)
        print(f"benchmark: +{n} bars for {config.benchmark_primary}")
    except Exception as exc:
        # A missing benchmark degrades the report to absolute returns only; it
        # must not take down signal generation.
        print(f"::warning::benchmark fetch failed: {type(exc).__name__}: {exc}",
              file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
