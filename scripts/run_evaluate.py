#!/usr/bin/env python3
"""Mark the record to market and rebuild the public report.

Runs on a schedule, independently of signal generation. It reads committed
snapshots and committed prices and writes only derived artifacts, so it can be
re-run at any time without changing the record itself.

The separation is deliberate: nothing in this script can influence what was
picked, and a bug here can be fixed and the report regenerated without touching
a single snapshot.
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
from trackrecord.data.providers import FdrProvider  # noqa: E402
from trackrecord.data.store import PriceStore  # noqa: E402
from trackrecord.record import metrics, portfolio  # noqa: E402
from trackrecord.record.snapshot import list_snapshot_paths, load_snapshot  # noqa: E402
from trackrecord.report.build import build_all  # noqa: E402


def tickers_on_record(snapshots: list[dict]) -> list[str]:
    out: set[str] = set()
    for s in snapshots:
        for p in s.get("picks", []):
            out.add(str(p["ticker"]).zfill(6))
    return sorted(out)


def refresh_prices(config, store: PriceStore, snapshots: list[dict],
                   lookback_days: int) -> dict:
    """Top up prices for names the record holds or has held.

    Only these matter here: the evaluator marks the existing record to market
    and has no business touching anything the screen never picked.
    """
    tickers = tickers_on_record(snapshots)
    if not tickers:
        return {"status": "skipped", "reason": "no tickers on record"}

    fdr = FdrProvider()
    if not fdr.available():
        return {"status": "failed", "reason": "FinanceDataReader not installed"}

    sessions = store.sessions()
    start = (sessions[-1].date() - timedelta(days=7)) if len(sessions) \
        else (date.today() - timedelta(days=lookback_days))
    end = date.today()

    frames, failed = [], []
    for t in tickers:
        try:
            df = fdr.prices(t, start, end)
            if not df.empty:
                frames.append(df)
        except Exception as exc:
            failed.append(f"{t}: {type(exc).__name__}")
    if not frames:
        # A fetch failure must not be silent: the report says the record is
        # stale rather than showing an unchanged curve as if nothing happened.
        return {"status": "failed", "reason": "no bars returned",
                "errors": failed[:10]}

    bars = pd.concat(frames, ignore_index=True)
    restated = store.detect_restatements(bars)
    added = store.append(bars)

    # The benchmark is marked to market too, or excess return silently freezes.
    bench_symbol = config.raw.get("data", {}).get("benchmark_symbol", "KS11")
    try:
        bdf = fdr.index_prices(bench_symbol, start, end)
        if not bdf.empty:
            bdf["ticker"] = config.benchmark_primary
            store.append(bdf)
    except Exception as exc:
        failed.append(f"benchmark: {type(exc).__name__}")

    return {
        "status": "ok",
        "provider": fdr.name,
        "bars_added": int(added),
        "tickers_failed": len(failed),
        "restatements": (
            restated.assign(date=restated["date"].dt.strftime("%Y-%m-%d"))
            .to_dict("records") if not restated.empty else []
        ),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--no-fetch", action="store_true", help="use the committed store only")
    ap.add_argument("--lookback-days", type=int, default=500)
    args = ap.parse_args()

    config = load_config(args.config)
    store = PriceStore(REPO_ROOT / "prices")

    snapshots = [load_snapshot(p) for p in list_snapshot_paths(REPO_ROOT)]
    if not snapshots:
        print("no snapshots yet - nothing to evaluate")
        return 0

    fetch_info = (
        {"status": "skipped", "reason": "--no-fetch"}
        if args.no_fetch
        else refresh_prices(config, store, snapshots, args.lookback_days)
    )
    print("price refresh:", json.dumps(fetch_info, ensure_ascii=False)[:600])

    opens = store.opens()
    closes = store.closes()
    if opens.empty or closes.empty:
        print("price store is empty - cannot evaluate", file=sys.stderr)
        return 1

    result = portfolio.run(
        snapshots=snapshots,
        opens=opens,
        closes=closes,
        costs=config.costs,
        market_of=store.market_map(),
    )
    if result.equity.empty:
        print("no realized positions yet (signals still pending their entry session)")
        return 0

    bench = _benchmark_returns(store, config, result.equity.index)

    stats = metrics.compute(
        equity=result.equity,
        returns=result.returns,
        benchmark_returns=bench,
        n_rebalances=int(len(result.turnover)),
        turnover=result.turnover,
        total_costs=result.total_costs,
    )
    closed = metrics.closed_position_stats(result.trades)
    for k, v in closed.items():
        setattr(stats, k, v)

    build_all(
        repo_root=REPO_ROOT,
        config=config,
        snapshots=snapshots,
        result=result,
        stats=stats,
        benchmark=bench,
        fetch_info=fetch_info,
    )

    print(metrics.interpretation(stats))
    print(
        f"equity {result.equity.iloc[0]:,.0f} -> {result.equity.iloc[-1]:,.0f} "
        f"({stats.total_return:+.2%}), gaps={result.n_gaps}, trades={len(result.trades)}"
    )
    return 0


def _benchmark_returns(store, config, index) -> pd.Series | None:
    """Benchmark series from the vendored store, if the index is tracked there.

    Index levels are stored like any other ticker (e.g. "KOSPI" as the ticker).
    If the benchmark has not been collected yet, the report says so rather than
    silently comparing against nothing.
    """
    closes = store.closes()
    key = config.benchmark_primary
    if key not in closes.columns:
        return None
    s = closes[key].reindex(index).ffill()
    return s.pct_change().fillna(0.0)


if __name__ == "__main__":
    raise SystemExit(main())
