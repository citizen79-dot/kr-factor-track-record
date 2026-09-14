#!/usr/bin/env python3
"""Collect everything the record needs, and commit it.

Three stores, all append-only:

  prices/universe_YYYY.csv      one snapshot per day of the whole KRX listing
  prices/ohlcv_YYYY.csv         price history per name
  prices/fundamentals_YYYY.csv  filed financial statements

The universe snapshot is the one that has to run every day. The listing service
only ever reports the present, so the snapshot is the only way a past date's
membership - including names that have since delisted - survives at all.

Fundamentals are refreshed only on decision dates, and only for names that
already cleared the liquidity screen. Filings change quarterly; requesting every
company every day would spend the daily API quota on nothing.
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
from trackrecord.data.providers import DartProvider, FdrProvider, ProviderError  # noqa: E402
from trackrecord.data.store import (  # noqa: E402
    FundamentalStore, PriceStore, UniverseStore,
)
from trackrecord.record.cadence import is_decision_date  # noqa: E402

PRICES = REPO_ROOT / "prices"


def collect_universe(fdr: FdrProvider, config, as_of: date) -> pd.DataFrame:
    store = UniverseStore(PRICES)
    listing = fdr.listing(config.universe.get("markets", ["KOSPI", "KOSDAQ"]))
    listing.insert(0, "date", pd.Timestamp(as_of))
    n = store.append(listing)
    print(f"universe: {len(listing)} listed, +{n} new rows for {as_of}")
    return listing


def collect_prices(fdr: FdrProvider, store: PriceStore, tickers: list[str],
                   as_of: date, history_days: int) -> int:
    sessions = store.sessions()
    if len(sessions):
        start = sessions[-1].date() - timedelta(days=7)
    else:
        start = as_of - timedelta(days=history_days)
        print(f"prices: cold start, reaching back to {start}")

    frames, failed = [], 0
    for i, t in enumerate(tickers):
        try:
            df = fdr.prices(t, start, as_of)
            if not df.empty:
                frames.append(df)
        except Exception:
            failed += 1
        if i and i % 200 == 0:
            print(f"  ... {i}/{len(tickers)}")
    if not frames:
        raise ProviderError("no price data returned for any ticker")

    bars = pd.concat(frames, ignore_index=True)
    restated = store.detect_restatements(bars)
    if not restated.empty:
        _log_restatements(restated)
    n = store.append(bars)
    print(f"prices: +{n} bars ({failed} tickers failed)")
    return n


def collect_benchmark(fdr: FdrProvider, store: PriceStore, config, as_of: date):
    symbol = config.raw.get("data", {}).get("benchmark_symbol", "KS11")
    sessions = store.sessions()
    start = (sessions[-1].date() - timedelta(days=7)) if len(sessions) else as_of - timedelta(days=800)
    try:
        df = fdr.index_prices(symbol, start, as_of)
        if df.empty:
            raise ProviderError("empty")
        df["ticker"] = config.benchmark_primary
        n = store.append(df)
        print(f"benchmark: +{n} bars for {config.benchmark_primary} ({symbol})")
    except Exception as exc:
        # A missing benchmark degrades the report to absolute returns only. It
        # must never take down the rest of the collection.
        print(f"::warning::benchmark fetch failed: {type(exc).__name__}: {exc}",
              file=sys.stderr)


def collect_fundamentals(config, listing: pd.DataFrame, as_of: date) -> int:
    dart = DartProvider()
    if not dart.available():
        print("::warning::DART_API_KEY not set; fundamentals not collected",
              file=sys.stderr)
        return 0

    ustore = UniverseStore(PRICES)
    fstore = FundamentalStore(PRICES)

    # Only names that already clear the liquidity screen. The rest can never be
    # selected, so their filings are requests spent for nothing.
    min_adtv = float(config.universe.get("min_adtv_krw", 0))
    min_price = float(config.universe.get("min_price_krw", 0))
    adtv = ustore.adtv(as_of, window=int(config.universe.get("adtv_window_days", 60)))
    if adtv.empty:
        adtv = listing.set_index("ticker")["value"]

    eligible = [
        t for t, row in listing.set_index("ticker").iterrows()
        if pd.to_numeric(row.get("close"), errors="coerce") >= min_price
        and float(adtv.get(t, 0) or 0) >= min_adtv
    ]
    print(f"fundamentals: {len(eligible)} names clear the liquidity screen")

    corp_map = dart.corp_map()
    print(f"fundamentals: {len(corp_map)} DART corp codes mapped")

    rows = dart.fundamentals_for(eligible, corp_map, as_of)
    n = fstore.append(rows)
    print(f"fundamentals: +{n} filed statements "
          f"({len(rows)} fetched, {len(eligible) - len(rows)} with nothing on file)")
    return n


def _log_restatements(restated: pd.DataFrame):
    path = REPO_ROOT / "reports" / "restatements.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        for _, row in restated.iterrows():
            fh.write(json.dumps({
                "detected_at": datetime.now().isoformat(timespec="seconds"),
                "date": str(row["date"])[:10], "ticker": row["ticker"],
                "on_record": float(row["close_old"]),
                "vendor_now": float(row["close_new"]),
            }, ensure_ascii=False) + "\n")
    print(f"::warning::{len(restated)} historical price(s) differ from the record; "
          f"logged and NOT applied")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--as-of", default=date.today().isoformat())
    ap.add_argument("--history-days", type=int, default=700,
                    help="how far back to reach on a cold start")
    ap.add_argument("--skip-fundamentals", action="store_true")
    ap.add_argument("--force-fundamentals", action="store_true")
    ap.add_argument("--config", default=None)
    args = ap.parse_args()

    as_of = datetime.strptime(args.as_of, "%Y-%m-%d").date()
    config = load_config(args.config)

    fdr = FdrProvider()
    if not fdr.available():
        print("FinanceDataReader is not installed", file=sys.stderr)
        return 1

    listing = collect_universe(fdr, config, as_of)
    store = PriceStore(PRICES)
    collect_prices(fdr, store, sorted(listing["ticker"]), as_of, args.history_days)
    collect_benchmark(fdr, store, config, as_of)

    want_fundamentals = args.force_fundamentals or (
        not args.skip_fundamentals and is_decision_date(as_of, config.cadence)
    )
    if want_fundamentals:
        try:
            collect_fundamentals(config, listing, as_of)
        except ProviderError as exc:
            # Quota exhaustion is recoverable: the next decision date tries
            # again, and the screen falls back to the last filed statements.
            print(f"::warning::fundamentals: {exc}", file=sys.stderr)
    else:
        print("fundamentals: not a decision date, skipped")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
