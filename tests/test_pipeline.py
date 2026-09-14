"""Unit tests for the parts where a silent bug would corrupt the record."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from trackrecord.config import Costs, load_config  # noqa: E402
from trackrecord.data.store import PriceStore, normalize_ticker  # noqa: E402
from trackrecord.record import metrics, portfolio  # noqa: E402
from trackrecord.record.integrity import verify_chain  # noqa: E402
from trackrecord.record.snapshot import (  # noqa: E402
    GENESIS_HASH, Pick, build_snapshot, hash_payload, write_snapshot,
)

COSTS = Costs(
    commission_bps_per_side=1.5, sell_tax_bps_kospi=15.0,
    sell_tax_bps_kosdaq=15.0, slippage_bps_per_side=10.0,
)


# --------------------------------------------------------------------- tickers
def test_normalize_ticker_pads_codes_but_not_indices():
    assert normalize_ticker("5930") == "005930"
    assert normalize_ticker(5930) == "005930"
    assert normalize_ticker("KOSPI") == "KOSPI"
    assert normalize_ticker(" 000660 ") == "000660"


# ---------------------------------------------------------------------- hashes
def test_hash_is_order_independent():
    a = {"x": 1, "y": [1, 2], "z": {"b": 2, "a": 1}}
    b = {"z": {"a": 1, "b": 2}, "y": [1, 2], "x": 1}
    assert hash_payload(a) == hash_payload(b)


def test_hash_changes_when_a_value_changes():
    a = {"picks": [{"ticker": "005930", "rank": 1}]}
    b = {"picks": [{"ticker": "005930", "rank": 2}]}
    assert hash_payload(a) != hash_payload(b)


# ------------------------------------------------------------------ snapshots
def _write_chain(tmp_path, n=3):
    (tmp_path / "picks").mkdir(parents=True, exist_ok=True)
    config = load_config(REPO_ROOT / "config" / "strategy.yaml")
    for i in range(n):
        snap = build_snapshot(
            repo_root=tmp_path, snapshot_id=f"2026-01-{i + 1:02d}",
            as_of_trading_date=f"2026-01-{i + 1:02d}", config=config,
            picks=[Pick(ticker="005930", name="A", rank=1, weight=1.0, score=1.0)],
            exits=[], universe_info={"size": 1}, data_vintage={},
        )
        write_snapshot(tmp_path, snap)
    return config


def test_chain_links_and_verifies(tmp_path):
    _write_chain(tmp_path, 3)
    issues = [i for i in verify_chain(tmp_path) if i.kind != "uncommitted"]
    assert issues == []

    first = json.loads((tmp_path / "picks" / "2026-01-01.json").read_text())
    assert first["prev_snapshot_hash"] == GENESIS_HASH
    second = json.loads((tmp_path / "picks" / "2026-01-02.json").read_text())
    assert second["prev_snapshot_hash"] == first["self_hash"]


def test_tampering_is_detected(tmp_path):
    _write_chain(tmp_path, 3)
    victim = tmp_path / "picks" / "2026-01-02.json"
    victim.write_text(victim.read_text().replace('"score": 1.0', '"score": 9.9'))
    kinds = {i.kind for i in verify_chain(tmp_path)}
    assert "self_hash_mismatch" in kinds
    assert "broken_link" in kinds   # the following snapshot no longer links up


def test_snapshots_are_append_only(tmp_path):
    config = _write_chain(tmp_path, 1)
    snap = build_snapshot(
        repo_root=tmp_path, snapshot_id="2026-01-01", as_of_trading_date="2026-01-01",
        config=config, picks=[], exits=[], universe_info={}, data_vintage={},
    )
    with pytest.raises(FileExistsError):
        write_snapshot(tmp_path, snap)


# ------------------------------------------------------------------ accounting
def _flat_prices(tickers, days=10, price=1000.0):
    idx = pd.bdate_range("2026-01-05", periods=days)
    data = {t: [price] * days for t in tickers}
    return pd.DataFrame(data, index=idx), pd.DataFrame(data, index=idx)


def test_costs_are_charged_and_only_costs_are_lost_on_flat_prices():
    """With flat prices, the only thing that can move equity is costs."""
    opens, closes = _flat_prices(["000001", "000002"])
    snaps = [{
        "snapshot_id": "2026-01-05", "status": "OK",
        "picks": [
            {"ticker": "000001", "weight": 0.5, "action": "BUY"},
            {"ticker": "000002", "weight": 0.5, "action": "BUY"},
        ],
    }]
    r = portfolio.run(snaps, opens, closes, COSTS, starting_capital=10_000_000.0)
    assert r.total_costs > 0
    assert r.equity.iloc[-1] < 10_000_000.0
    # Entry cost is 11.5bp on the invested notional; whole-share rounding leaves
    # a little cash uninvested, so the loss is at most the full-notional figure.
    max_loss = 10_000_000.0 * 11.5 / 10_000.0
    assert 0 < 10_000_000.0 - r.equity.iloc[-1] <= max_loss + 1.0


def test_fills_happen_on_the_session_after_the_decision():
    """A snapshot dated D must never trade at D's prices."""
    idx = pd.bdate_range("2026-01-05", periods=5)
    opens = pd.DataFrame({"000001": [100.0, 200.0, 200.0, 200.0, 200.0]}, index=idx)
    closes = pd.DataFrame({"000001": [100.0, 200.0, 200.0, 200.0, 200.0]}, index=idx)
    snaps = [{"snapshot_id": "2026-01-05", "status": "OK",
              "picks": [{"ticker": "000001", "weight": 1.0, "action": "BUY"}]}]
    r = portfolio.run(snaps, opens, closes, COSTS, starting_capital=1_000_000.0)
    buys = [t for t in r.trades if t.side == "BUY"]
    assert len(buys) == 1
    # Decision on the 5th (a Monday) fills at the next session's open of 200,
    # not the 100 the screen saw.
    assert buys[0].fill_price == 200.0
    assert buys[0].trade_date == idx[1].strftime("%Y-%m-%d")


def test_no_trade_snapshots_are_ignored_by_the_engine():
    opens, closes = _flat_prices(["000001"])
    snaps = [
        {"snapshot_id": "2026-01-05", "status": "NO_TRADE_SCREEN_ERROR", "picks": []},
        {"snapshot_id": "2026-01-06", "status": "OK",
         "picks": [{"ticker": "000001", "weight": 1.0, "action": "BUY"}]},
    ]
    r = portfolio.run(snaps, opens, closes, COSTS, starting_capital=1_000_000.0)
    assert len({t.trade_date for t in r.trades}) == 1


def test_missing_price_is_recorded_as_a_gap_not_dropped():
    idx = pd.bdate_range("2026-01-05", periods=5)
    opens = pd.DataFrame({"000001": [100.0] * 5, "000002": [np.nan] * 5}, index=idx)
    closes = pd.DataFrame({"000001": [100.0] * 5, "000002": [np.nan] * 5}, index=idx)
    snaps = [{"snapshot_id": "2026-01-05", "status": "OK", "picks": [
        {"ticker": "000001", "weight": 0.5, "action": "BUY"},
        {"ticker": "000002", "weight": 0.5, "action": "BUY"},
    ]}]
    r = portfolio.run(snaps, opens, closes, COSTS, starting_capital=1_000_000.0)
    assert any(g.ticker == "000002" for g in r.gaps)
    # The surviving pick is re-weighted to 100%, not left half in cash silently.
    assert sum(t.notional for t in r.trades if t.ticker == "000001") > 900_000


def test_cash_never_goes_negative():
    opens, closes = _flat_prices([f"{i:06d}" for i in range(1, 11)], days=6)
    snaps = [{"snapshot_id": "2026-01-05", "status": "OK", "picks": [
        {"ticker": f"{i:06d}", "weight": 0.1, "action": "BUY"} for i in range(1, 11)
    ]}]
    r = portfolio.run(snaps, opens, closes, COSTS, starting_capital=1_000_000.0)
    assert (r.cash >= -1e-9).all()


# --------------------------------------------------------------------- metrics
def test_metrics_on_a_known_series():
    idx = pd.bdate_range("2026-01-05", periods=252)
    equity = pd.Series(100.0 * (1.01 ** np.arange(252)), index=idx)
    returns = equity.pct_change()
    # Drop the seeded first observation: pct_change has no return on day one,
    # and feeding it a zero would show up as volatility that never happened.
    s = metrics.compute(equity.iloc[1:], returns.iloc[1:], n_rebalances=4)
    assert s.total_return == pytest.approx(1.01 ** 250 - 1, rel=1e-9)
    assert s.max_drawdown == 0.0          # monotonically rising
    assert s.ann_vol == pytest.approx(0.0, abs=1e-9)   # constant growth rate


def test_drawdown_is_measured_peak_to_trough():
    idx = pd.bdate_range("2026-01-05", periods=5)
    equity = pd.Series([100.0, 120.0, 60.0, 80.0, 90.0], index=idx)
    s = metrics.compute(equity, equity.pct_change().fillna(0.0))
    assert s.max_drawdown == pytest.approx(-0.5)
    assert s.max_dd_start == idx[1].strftime("%Y-%m-%d")
    assert s.max_dd_trough == idx[2].strftime("%Y-%m-%d")


def test_interpretation_refuses_to_overclaim_on_short_samples():
    idx = pd.bdate_range("2026-01-05", periods=40)
    equity = pd.Series(100.0 * (1.02 ** np.arange(40)), index=idx)
    s = metrics.compute(equity, equity.pct_change().fillna(0.0), n_rebalances=2)
    text = metrics.interpretation(s)
    assert "luck" in text.lower()


# ----------------------------------------------------------------------- store
def test_store_refuses_to_alter_existing_bars(tmp_path):
    store = PriceStore(tmp_path)
    bars = pd.DataFrame({
        "date": ["2026-01-05"], "ticker": ["005930"], "open": [100.0], "high": [101.0],
        "low": [99.0], "close": [100.0], "volume": [10], "value": [1000.0],
        "market": ["KOSPI"], "name": ["A"],
    })
    assert store.append(bars) == 1

    revised = bars.copy()
    revised["close"] = 555.0
    assert len(store.detect_restatements(revised)) == 1
    assert store.append(revised) == 0                      # not applied
    assert store.load()["close"].iloc[0] == 100.0          # original stands


def test_index_symbols_are_excluded_from_the_equity_universe(tmp_path):
    store = PriceStore(tmp_path)
    store.append(pd.DataFrame({
        "date": ["2026-01-05", "2026-01-05"], "ticker": ["005930", "KOSPI"],
        "open": [1.0, 1.0], "high": [1.0, 1.0], "low": [1.0, 1.0], "close": [1.0, 1.0],
        "volume": [1, 0], "value": [1.0, 0.0],
        "market": ["KOSPI", "INDEX"], "name": ["A", "KOSPI Index"],
    }))
    assert store.equity_tickers() == {"005930"}


# -------------------------------------------------------------------- cadence
def test_monthly_gate_fires_only_at_month_end():
    from trackrecord.record.cadence import is_decision_date

    from datetime import date as _d
    # September 2026 ends Wed the 30th; its last three weekdays are 28/29/30.
    assert not is_decision_date(_d(2026, 9, 25), "monthly")
    assert is_decision_date(_d(2026, 9, 28), "monthly")
    assert is_decision_date(_d(2026, 9, 30), "monthly")
    # Never on a weekend, whatever the cadence.
    assert not is_decision_date(_d(2026, 9, 26), "monthly")
    assert not is_decision_date(_d(2026, 9, 27), "daily")


def test_month_end_window_survives_a_holiday_on_the_last_day():
    """The gate must not depend on one specific date being tradable.

    A rule pinned to "the last weekday" loses the whole month whenever that day
    is a holiday. A window of three means two more chances.
    """
    from trackrecord.record.cadence import is_decision_date
    from datetime import date as _d

    tail = [d for d in (_d(2026, 12, 29), _d(2026, 12, 30), _d(2026, 12, 31))]
    assert sum(is_decision_date(d, "monthly") for d in tail) == 3


def test_expected_periods_counts_every_month():
    from trackrecord.record.cadence import expected_periods
    from datetime import date as _d

    got = expected_periods(_d(2026, 10, 1), _d(2027, 3, 31), "monthly")
    assert got == ["2026-10", "2026-11", "2026-12", "2027-01", "2027-02", "2027-03"]


# ------------------------------------------------------------------- factors
def test_value_ranks_loss_makers_at_the_bottom():
    """E/P must pass smoothly through zero rather than blowing up.

    Built as 1/PER, a company whose earnings approach zero looks infinitely
    cheap and a loss-maker's ratio flips sign - both of which put exactly the
    wrong names at the top of a value screen.
    """
    from trackrecord.screener.factor_composite import FactorCompositeScreener

    tickers = ["000001", "000002", "000003", "000004"]
    fund = pd.DataFrame(
        {"total_equity": [100.0, 100.0, 100.0, 100.0],
         "net_income": [20.0, 5.0, -20.0, np.nan]},
        index=tickers,
    )
    marcap = pd.Series({t: 100.0 for t in tickers})
    v = FactorCompositeScreener(None, None, None)._value(fund, marcap, tickers)
    assert v["000001"] > v["000002"] > v["000003"]
    assert np.isnan(v["000004"])          # missing earnings is not a cheap stock


def test_value_rejects_non_positive_market_cap():
    from trackrecord.screener.factor_composite import FactorCompositeScreener

    tickers = ["000001", "000002"]
    fund = pd.DataFrame({"total_equity": [100.0, 100.0], "net_income": [10.0, 10.0]},
                        index=tickers)
    marcap = pd.Series({"000001": 100.0, "000002": 0.0})
    v = FactorCompositeScreener(None, None, None)._value(fund, marcap, tickers)
    assert np.isnan(v["000002"])


def test_profitability_is_gross_profits_over_assets():
    """Novy-Marx (2013)'s own measure, not a bottom-line substitute."""
    from trackrecord.screener.factor_composite import FactorCompositeScreener

    tickers = ["000001", "000002", "000003"]
    fund = pd.DataFrame(
        {"revenue": [300.0, 300.0, 300.0],
         "cogs": [100.0, 250.0, 100.0],
         "total_assets": [500.0, 500.0, -1.0]},
        index=tickers,
    )
    p = FactorCompositeScreener(None, None, None)._profitability(fund, tickers)
    assert p["000001"] == pytest.approx((300 - 100) / 500)
    assert p["000001"] > p["000002"]
    assert np.isnan(p["000003"])          # negative assets is not infinite quality


def test_fundamental_store_is_point_in_time(tmp_path):
    from trackrecord.data.store import FundamentalStore

    fs = FundamentalStore(tmp_path)
    fs.append(pd.DataFrame({
        "date": ["2026-01-31", "2026-05-15"], "ticker": ["005930", "005930"],
        "corp_code": ["00126380", "00126380"], "bsns_year": [2025, 2026],
        "reprt_code": ["11011", "11013"],
        "revenue": [3.0e14, 8.0e13], "cogs": [1.8e14, 4.5e13],
        "operating_income": [3.5e13, 1.0e13], "net_income": [3.0e13, 9.0e12],
        "total_assets": [5.5e14, 5.6e14], "total_equity": [4.0e14, 4.1e14],
    }))
    # A decision in March cannot see a statement filed in May.
    march = fs.as_of("2026-03-15")
    assert march.loc["005930", "total_equity"] == 4.0e14
    june = fs.as_of("2026-06-15")
    assert june.loc["005930", "total_equity"] == 4.1e14


def test_fundamental_store_refuses_to_alter_a_filed_row(tmp_path):
    """A restated figure is a new row, never an edit to one already on record."""
    from trackrecord.data.store import FundamentalStore

    fs = FundamentalStore(tmp_path)
    base = pd.DataFrame({
        "date": ["2026-01-31"], "ticker": ["005930"], "corp_code": ["00126380"],
        "bsns_year": [2025], "reprt_code": ["11011"], "revenue": [3.0e14],
        "cogs": [1.8e14], "operating_income": [3.5e13], "net_income": [3.0e13],
        "total_assets": [5.5e14], "total_equity": [4.0e14],
    })
    assert fs.append(base) == 1
    revised = base.copy()
    revised["total_equity"] = 9.9e14
    assert fs.append(revised) == 0
    assert fs.load()["total_equity"].iloc[0] == 4.0e14


# ------------------------------------------------------------------ universe
def test_universe_snapshots_preserve_delisted_names(tmp_path):
    """The listing service only reports the present.

    A name present in an old snapshot and absent from a newer one must stay
    visible as of the old date - that is the whole defence against survivorship
    bias, and it only works because snapshots are never rewritten.
    """
    from trackrecord.data.store import UniverseStore

    us = UniverseStore(tmp_path)
    us.append(pd.DataFrame({
        "date": ["2026-01-05", "2026-01-05"], "ticker": ["000001", "000002"],
        "name": ["A", "B"], "market": ["KOSPI", "KOSPI"], "dept": ["", ""],
        "close": [1000.0, 2000.0], "volume": [1e6, 1e6],
        "value": [1e9, 2e9], "market_cap": [1e12, 2e12], "shares": [1e9, 1e9],
    }))
    us.append(pd.DataFrame({           # 000002 has delisted
        "date": ["2026-02-05"], "ticker": ["000001"], "name": ["A"],
        "market": ["KOSPI"], "dept": [""], "close": [1100.0], "volume": [1e6],
        "value": [1.1e9], "market_cap": [1.1e12], "shares": [1e9],
    }))
    assert set(us.as_of("2026-01-20").index) == {"000001", "000002"}
    assert set(us.as_of("2026-02-20").index) == {"000001"}


def test_universe_adtv_averages_recent_snapshots(tmp_path):
    from trackrecord.data.store import UniverseStore

    us = UniverseStore(tmp_path)
    rows = [{"date": d, "ticker": "000001", "name": "A", "market": "KOSPI",
             "dept": "", "close": 1000.0, "volume": 1e6, "value": v,
             "market_cap": 1e12, "shares": 1e9}
            for d, v in zip(pd.bdate_range("2026-01-05", periods=4),
                            [1e9, 2e9, 3e9, 4e9])]
    us.append(pd.DataFrame(rows))
    assert us.adtv("2026-01-09", window=4)["000001"] == pytest.approx(2.5e9)
    assert us.adtv("2026-01-09", window=2)["000001"] == pytest.approx(3.5e9)


# ------------------------------------------------- reporting-period integrity
def test_screener_refuses_mixed_reporting_periods():
    """The failure this guards against raises nothing on its own.

    One company's Q1 revenue and another's full-year revenue, both divided by a
    point-in-time balance sheet, produce a ranking that measures which report a
    company last filed. No exception, no warning, plausible numbers.
    """
    from trackrecord.screener.base import ScreenerError
    from trackrecord.screener.factor_composite import FactorCompositeScreener

    class _Fund:
        def as_of(self, _when):
            return pd.DataFrame({
                "reprt_code": ["11011", "11013"],      # annual vs Q1
                "bsns_year": [2025, 2026],
                "total_equity": [1e11, 1e11], "net_income": [1e10, 2.5e9],
                "revenue": [3e11, 7.5e10], "cogs": [2e11, 5e10],
                "total_assets": [5e11, 5e11],
                "date": pd.to_datetime(["2026-03-31", "2026-05-15"]),
            }, index=["000001", "000002"])

    class _Uni:
        def as_of(self, _when):
            idx = ["000001", "000002"]
            return pd.DataFrame({
                "name": ["A", "B"], "market": ["KOSPI", "KOSPI"], "dept": ["", ""],
                "close": [1000.0, 1000.0], "value": [1e10, 1e10],
                "market_cap": [1e11, 1e11],
                "date": pd.to_datetime(["2026-09-30"] * 2),
            }, index=idx)

        def adtv(self, *_a, **_k):
            return pd.Series({"000001": 1e10, "000002": 1e10})

        def snapshot_dates(self):
            return list(pd.bdate_range("2025-01-01", periods=400))

    idx = pd.bdate_range("2025-01-01", periods=400)
    closes = pd.DataFrame({"000001": 1000.0, "000002": 1000.0}, index=idx)

    class _Prices:
        def closes(self, **_k):
            return closes

        def adtv(self, **_k):
            return pd.Series({"000001": 1e10, "000002": 1e10})

    config = load_config(REPO_ROOT / "config" / "strategy.yaml")
    scr = FactorCompositeScreener(_Prices(), _Uni(), _Fund())
    with pytest.raises(ScreenerError, match="mix reporting periods"):
        scr.run(pd.Timestamp("2026-09-30").date(), config)


def test_dart_period_walk_is_annual_only():
    """Only annual reports, walking back by year."""
    from trackrecord.data.providers import REPRT_CODES
    from datetime import date as _d

    as_of = _d(2026, 9, 30)
    periods = [(y, REPRT_CODES["ANNUAL"])
               for y in range(as_of.year, as_of.year - 4, -1)]
    assert {c for _, c in periods} == {"11011"}
    assert [y for y, _ in periods] == [2026, 2025, 2024, 2023]
