"""Typed access to config/strategy.yaml.

The config file is part of the track record: its hash is stamped into every
snapshot so that any reader can tell which ruleset produced a given pick.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = REPO_ROOT / "config" / "strategy.yaml"


@dataclass(frozen=True)
class Costs:
    commission_bps_per_side: float
    sell_tax_bps_kospi: float
    sell_tax_bps_kosdaq: float
    slippage_bps_per_side: float

    def entry_cost_bps(self) -> float:
        """Round-trip costs are split so entry and exit are charged separately."""
        return self.commission_bps_per_side + self.slippage_bps_per_side

    def exit_cost_bps(self, market: str = "KOSPI") -> float:
        tax = (
            self.sell_tax_bps_kosdaq
            if market.upper() == "KOSDAQ"
            else self.sell_tax_bps_kospi
        )
        return self.commission_bps_per_side + self.slippage_bps_per_side + tax


@dataclass(frozen=True)
class Portfolio:
    n_positions: int
    weighting: str
    max_weight: float
    entry_rule: str
    exit_rule: str
    allow_partial_fill: bool
    cash_when_fewer_picks: bool


@dataclass(frozen=True)
class Config:
    raw: dict[str, Any]
    path: Path
    config_hash: str

    strategy_name: str
    strategy_version: str
    cadence: str
    rebalance_weekday: str
    decision_time_kst: str
    portfolio: Portfolio
    costs: Costs
    benchmark_primary: str
    benchmark_secondary: list[str] = field(default_factory=list)
    providers: list[str] = field(default_factory=list)

    @property
    def universe(self) -> dict[str, Any]:
        return self.raw.get("universe", {})

    @property
    def llm(self) -> dict[str, Any]:
        return self.raw.get("llm", {})


def load_config(path: Path | str | None = None) -> Config:
    p = Path(path) if path else DEFAULT_CONFIG_PATH
    text = p.read_text(encoding="utf-8")
    raw = yaml.safe_load(text)

    # Hash the file bytes, not the parsed dict: comments are part of the rules
    # a reader sees, and we want the stamp to change if they change.
    config_hash = "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()

    pf = raw["portfolio"]
    cs = raw["costs"]
    return Config(
        raw=raw,
        path=p,
        config_hash=config_hash,
        strategy_name=raw["strategy"]["name"],
        strategy_version=str(raw["strategy"]["version"]),
        cadence=raw["schedule"]["cadence"],
        rebalance_weekday=raw["schedule"].get("rebalance_weekday", "FRI"),
        decision_time_kst=raw["schedule"].get("decision_time_kst", "16:30"),
        portfolio=Portfolio(
            n_positions=int(pf["n_positions"]),
            weighting=pf.get("weighting", "equal"),
            max_weight=float(pf.get("max_weight", 1.0)),
            entry_rule=pf.get("entry_rule", "next_session_open"),
            exit_rule=pf.get("exit_rule", "next_session_open"),
            allow_partial_fill=bool(pf.get("allow_partial_fill", False)),
            cash_when_fewer_picks=bool(pf.get("cash_when_fewer_picks", True)),
        ),
        costs=Costs(
            commission_bps_per_side=float(cs["commission_bps_per_side"]),
            sell_tax_bps_kospi=float(cs["sell_tax_bps_kospi"]),
            sell_tax_bps_kosdaq=float(cs["sell_tax_bps_kosdaq"]),
            slippage_bps_per_side=float(cs["slippage_bps_per_side"]),
        ),
        benchmark_primary=raw["benchmark"]["primary"],
        benchmark_secondary=list(raw["benchmark"].get("secondary", [])),
        providers=list(raw.get("data", {}).get("providers", ["pykrx"])),
    )
