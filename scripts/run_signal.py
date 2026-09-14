#!/usr/bin/env python3
"""Generate one signal snapshot and write it to picks/.

Run after the Korean close on each rebalance date. This script must never look
at anything that happened after the decision date, and must never modify a
snapshot that already exists.

Failure policy: if the screen cannot be computed, write a NO_TRADE snapshot
explaining why, rather than writing nothing. A missing date in the record is
indistinguishable from a deleted bad call; an explicit NO_TRADE entry is not.
"""

from __future__ import annotations

import argparse
import sys
import traceback
from datetime import date, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from trackrecord.config import load_config  # noqa: E402
from trackrecord.data.store import (  # noqa: E402
    FundamentalStore, PriceStore, UniverseStore,
)
from trackrecord.record.snapshot import Pick, build_snapshot, write_snapshot  # noqa: E402
from trackrecord.record.cadence import is_decision_date, period_key  # noqa: E402
from trackrecord.screener.base import ScreenerError  # noqa: E402


def build_screener(config, store, universe, fundamentals):
    from trackrecord.screener.factor_composite import FactorCompositeScreener

    return FactorCompositeScreener(store, universe, fundamentals)


def assign_weights(candidates, config) -> list[Pick]:
    n = min(len(candidates), config.portfolio.n_positions)
    chosen = candidates[:n]
    if config.portfolio.weighting == "equal":
        w = 1.0 / n if n else 0.0
        weights = [w] * n
    else:
        scores = [max(c.score, 0.0) for c in chosen]
        total = sum(scores) or 1.0
        weights = [s / total for s in scores]
    weights = [min(w, config.portfolio.max_weight) for w in weights]
    total = sum(weights) or 1.0
    weights = [w / total for w in weights]

    return [
        Pick(
            ticker=c.ticker, name=c.name, rank=i + 1, weight=round(weights[i], 6),
            score=round(c.score, 6), market=c.market, ref_close=c.ref_close,
            factors=c.factors, action="BUY",
        )
        for i, c in enumerate(chosen)
    ]


def _periods_on_record(repo_root: Path, cadence: str) -> set[str]:
    from trackrecord.record.snapshot import list_snapshot_paths

    return {
        period_key(datetime.strptime(p.stem, "%Y-%m-%d").date(), cadence)
        for p in list_snapshot_paths(repo_root)
    }


def previous_holdings(repo_root: Path) -> set[str]:
    from trackrecord.record.snapshot import list_snapshot_paths, load_snapshot

    paths = list_snapshot_paths(repo_root)
    for p in reversed(paths):
        snap = load_snapshot(p)
        if snap.get("status") == "OK" and snap.get("picks"):
            return {str(x["ticker"]) for x in snap["picks"]}
    return set()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--as-of", default=date.today().isoformat())
    ap.add_argument("--config", default=None)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true",
                    help="ignore the cadence gate (manual dispatch only)")
    args = ap.parse_args()

    as_of = datetime.strptime(args.as_of, "%Y-%m-%d").date()
    config = load_config(args.config)
    store = PriceStore(REPO_ROOT / "prices")
    universe = UniverseStore(REPO_ROOT / "prices")
    fundamentals = FundamentalStore(REPO_ROOT / "prices")

    # The workflow fires every weekday; most of those days are not decision
    # dates and must exit without writing anything.
    if not args.force and not args.dry_run:
        if not is_decision_date(as_of, config.cadence):
            print(f"{as_of} is not a {config.cadence} decision date - nothing to do")
            return 0
        this_period = period_key(as_of, config.cadence)
        if this_period in _periods_on_record(REPO_ROOT, config.cadence):
            print(f"period {this_period} already has a snapshot - nothing to do")
            return 0

    held_before = previous_holdings(REPO_ROOT)

    try:
        screener = build_screener(config, store, universe, fundamentals)
        out = screener.run(as_of, config)
        picks = assign_weights(out.candidates, config)
        kept = {p.ticker for p in picks}
        exits = [
            {"ticker": t, "reason": "dropped_out_of_screen"}
            for t in sorted(held_before - kept)
        ]
        snap = build_snapshot(
            repo_root=REPO_ROOT,
            snapshot_id=as_of.isoformat(),
            as_of_trading_date=out.data_vintage.get("price_asof", as_of.isoformat()),
            config=config,
            picks=picks,
            exits=exits,
            universe_info={
                "definition": out.universe_definition,
                "size": out.universe_size,
                "screener": f"{screener.name}@{screener.version}",
            },
            data_vintage=out.data_vintage,
            llm_commentary=None,
            status="OK",
            status_detail="",
        )
    except ScreenerError as exc:
        snap = _no_trade(REPO_ROOT, config, as_of, held_before, "NO_TRADE_SCREEN_ERROR", str(exc))
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        snap = _no_trade(
            REPO_ROOT, config, as_of, held_before, "NO_TRADE_UNEXPECTED_ERROR",
            f"{type(exc).__name__}: {exc}",
        )

    if args.dry_run:
        print(snap.to_json())
        return 0

    path = write_snapshot(REPO_ROOT, snap)
    print(f"wrote {path}  status={snap.status}  picks={len(snap.picks)}")
    print(f"self_hash={snap.self_hash}")
    return 0 if snap.status == "OK" else 2


def _no_trade(repo_root, config, as_of, held_before, status, detail):
    from trackrecord.record.snapshot import build_snapshot

    print(f"[{status}] {detail}", file=sys.stderr)
    return build_snapshot(
        repo_root=repo_root,
        snapshot_id=as_of.isoformat(),
        as_of_trading_date=as_of.isoformat(),
        config=config,
        picks=[],
        exits=[],
        universe_info={"definition": "n/a", "size": 0},
        data_vintage={},
        llm_commentary=None,
        status=status,
        status_detail=detail[:1000],
    )


if __name__ == "__main__":
    raise SystemExit(main())
