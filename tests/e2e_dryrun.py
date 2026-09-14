#!/usr/bin/env python3
"""End-to-end exercise of the pipeline against synthetic prices.

WHAT THIS IS: a test that the machinery works - snapshots chain, accounting
balances, metrics compute, report renders.

WHAT THIS IS NOT: a backtest, and not a track record. It generates historical
snapshots in one pass, which is exactly the thing the real pipeline must never
do. Nothing produced here may ever be committed to picks/ or prices/.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from trackrecord.config import load_config  # noqa: E402
from trackrecord.data.store import (  # noqa: E402
    FundamentalStore, PriceStore, UniverseStore,
)
from trackrecord.record import metrics, portfolio  # noqa: E402
from trackrecord.record.integrity import render_report, verify_chain  # noqa: E402
from trackrecord.record.snapshot import (  # noqa: E402
    Pick, build_snapshot, list_snapshot_paths, load_snapshot, write_snapshot,
)
from trackrecord.report.build import build_all  # noqa: E402
from trackrecord.screener.factor_composite import FactorCompositeScreener  # noqa: E402


def main() -> int:
    fixture = REPO_ROOT / ".fixture_prices"
    if not fixture.exists():
        print("run tests/make_fixture.py first", file=sys.stderr)
        return 1

    sandbox = Path(tempfile.mkdtemp(prefix="tr_e2e_"))
    (sandbox / "picks").mkdir()
    shutil.copytree(fixture, sandbox / "prices")
    config = load_config(REPO_ROOT / "config" / "strategy.yaml")
    store = PriceStore(sandbox / "prices")
    universe = UniverseStore(sandbox / "prices")
    fundamentals = FundamentalStore(sandbox / "prices")
    screener = FactorCompositeScreener(store, universe, fundamentals)

    sessions = store.sessions()
    warm = sessions[0] + pd.Timedelta(days=400)
    later = pd.Series(sessions[sessions >= warm])
    # Last trading session of each month, matching the configured cadence.
    decision_dates = later.groupby([later.dt.year, later.dt.month]).max().tolist()
    print(f"simulating {len(decision_dates)} decision dates "
          f"({decision_dates[0].date()} → {decision_dates[-1].date()})")

    held: set[str] = set()
    for d in decision_dates:
        as_of = d.date()
        out = screener.run(as_of, config)
        n = min(len(out.candidates), config.portfolio.n_positions)
        w = 1.0 / n
        picks = [
            Pick(ticker=c.ticker, name=c.name, rank=i + 1, weight=w,
                 score=c.score, market=c.market, ref_close=c.ref_close,
                 factors=c.factors)
            for i, c in enumerate(out.candidates[:n])
        ]
        kept = {p.ticker for p in picks}
        snap = build_snapshot(
            repo_root=sandbox, snapshot_id=as_of.isoformat(),
            as_of_trading_date=out.data_vintage["price_asof"], config=config,
            picks=picks,
            exits=[{"ticker": t, "reason": "dropped_out_of_screen"} for t in sorted(held - kept)],
            universe_info={"definition": out.universe_definition, "size": out.universe_size,
                           "screener": f"{screener.name}@{screener.version}"},
            data_vintage=out.data_vintage,
        )
        write_snapshot(sandbox, snap)
        held = kept

    # --- integrity -----------------------------------------------------------
    issues = [i for i in verify_chain(sandbox) if i.kind != "uncommitted"]
    print("\n[integrity]", render_report(issues).strip())
    assert not issues, "snapshot chain failed verification"

    # Tamper check: the chain must actually catch an edit.
    victim = list_snapshot_paths(sandbox)[len(decision_dates) // 2]
    original = victim.read_text()
    victim.write_text(original.replace('"rank": 1', '"rank": 99', 1))
    tampered = verify_chain(sandbox)
    assert any(i.kind == "self_hash_mismatch" for i in tampered), "tampering went undetected"
    print(f"[integrity] tamper detection works "
          f"({len(tampered)} issue(s) raised after editing one file)")
    victim.write_text(original)
    assert not [i for i in verify_chain(sandbox) if i.kind != "uncommitted"]

    # --- accounting ----------------------------------------------------------
    snapshots = [load_snapshot(p) for p in list_snapshot_paths(sandbox)]
    result = portfolio.run(
        snapshots=snapshots, opens=store.opens(), closes=store.closes(),
        costs=config.costs, market_of=store.market_map(),
    )
    print(f"\n[accounting] {len(result.trades)} trades, {result.n_gaps} gaps, "
          f"costs {result.total_costs:,.0f} KRW")

    _check_accounting(result, store, config)

    bench = store.closes()["KOSPI"].reindex(result.equity.index).ffill().pct_change().fillna(0.0)
    stats = metrics.compute(
        equity=result.equity, returns=result.returns, benchmark_returns=bench,
        n_rebalances=len(result.turnover), turnover=result.turnover,
        total_costs=result.total_costs,
    )
    for k, v in metrics.closed_position_stats(result.trades).items():
        setattr(stats, k, v)

    print(f"[metrics] total {stats.total_return:+.2%} vs bench "
          f"{stats.bench_total_return:+.2%} | Sharpe {stats.sharpe:.2f} "
          f"| MDD {stats.max_drawdown:.2%} | alpha t={stats.alpha_tstat:.2f}")
    print(f"[metrics] hit rate {stats.hit_rate:.1%} on {stats.n_closed_positions} "
          f"closed positions | turnover {stats.avg_turnover_per_rebalance:.1%}/rebalance")
    print("[interpretation]", metrics.interpretation(stats))

    # --- report --------------------------------------------------------------
    payload = build_all(
        repo_root=sandbox, config=config, snapshots=snapshots, result=result,
        stats=stats, benchmark=bench,
        fetch_info={"status": "skipped", "reason": "e2e fixture"},
    )
    html = (sandbox / "docs" / "index.html")
    print(f"\n[report] {html} ({html.stat().st_size:,} bytes), "
          f"{len(payload['equity'])} equity points")

    shutil.copytree(sandbox / "docs", REPO_ROOT / ".e2e_out" / "docs", dirs_exist_ok=True)
    shutil.copytree(sandbox / "reports", REPO_ROOT / ".e2e_out" / "reports", dirs_exist_ok=True)
    shutil.copytree(sandbox / "picks", REPO_ROOT / ".e2e_out" / "picks", dirs_exist_ok=True)
    print(f"[report] copied to {REPO_ROOT / '.e2e_out'}")
    shutil.rmtree(sandbox)
    print("\nE2E PASSED")
    return 0


def _check_accounting(result, store, config):
    """Independent recomputation of the first holding period.

    The engine is only trustworthy if a second, simpler calculation agrees with
    it, so this rebuilds the first period's equity from raw prices by hand.
    """
    closes, opens = store.closes(), store.opens()
    first_day = result.equity.index[0]
    day1_trades = [t for t in result.trades if t.trade_date == first_day.strftime("%Y-%m-%d")]
    assert day1_trades, "no trades on the first session"
    assert all(t.side == "BUY" for t in day1_trades), "unexpected sell on day one"

    spent = sum(t.shares * t.effective_price for t in day1_trades)
    mark = sum(t.shares * float(closes.at[first_day, t.ticker]) for t in day1_trades)
    expected_equity = (100_000_000.0 - spent) + mark
    actual = float(result.equity.iloc[0])
    assert abs(expected_equity - actual) < 1.0, (
        f"day-one equity mismatch: hand-computed {expected_equity:,.2f} "
        f"vs engine {actual:,.2f}"
    )

    for t in day1_trades:
        px = float(opens.at[first_day, t.ticker])
        assert abs(t.fill_price - px) < 1e-6, f"{t.ticker} did not fill at the open"
        bps = config.costs.entry_cost_bps()
        assert abs(t.effective_price - px * (1 + bps / 10_000)) < 1e-6, "entry cost wrong"

    # Costs must be strictly positive and bounded by a sane fraction of notional.
    notional = sum(t.notional for t in result.trades)
    assert result.total_costs > 0
    assert result.total_costs / notional < 0.01, "cost model implausibly large"

    # Equity must never go negative and cash must never go below zero.
    assert (result.equity > 0).all(), "equity went non-positive"
    assert (result.cash >= -1e-6).all(), "cash went negative - buys exceeded funds"
    print(f"[accounting] hand-check OK: day-one equity {actual:,.0f} KRW, "
          f"cost {result.total_costs / notional * 10_000:.1f} bp of traded notional")


if __name__ == "__main__":
    raise SystemExit(main())
