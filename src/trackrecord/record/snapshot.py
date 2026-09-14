"""Immutable signal snapshots.

A snapshot is the atomic unit of the track record: the complete set of decisions
made on one date, written once and never modified.

Two properties make it credible to an outside reader:

1. It is written and committed BEFORE the outcome is knowable. Git's commit
   timestamps and GitHub's push records are the external witness.
2. Each snapshot embeds the hash of the previous one, forming a chain. Editing
   any historical snapshot breaks every hash after it, which is detectable by
   anyone who clones the repo - including someone who does not trust the author.

The chain is not cryptographic proof of anything on its own (the author holds
the keys to the repo). It raises the cost of a silent retroactive edit from
"change one number" to "rewrite and force-push the whole history", which is
visible in the reflog and in anyone's existing clone.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "1.0.0"
GENESIS_HASH = "sha256:" + "0" * 64


def _canonical(obj: Any) -> str:
    """Deterministic JSON: sorted keys, no insignificant whitespace.

    The hash must not depend on dict ordering or formatting, or the chain would
    break for cosmetic reasons.
    """
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def hash_payload(payload: dict[str, Any]) -> str:
    return "sha256:" + hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def git_commit_sha(repo_root: Path) -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=10,
        )
        return out.stdout.strip() if out.returncode == 0 else "unknown"
    except Exception:
        return "unknown"


@dataclass
class Pick:
    ticker: str
    name: str
    rank: int
    weight: float
    score: float
    market: str = "KOSPI"
    ref_close: float | None = None
    factors: dict[str, float] = field(default_factory=dict)
    action: str = "BUY"


@dataclass
class Snapshot:
    snapshot_id: str                 # decision date, YYYY-MM-DD
    as_of_trading_date: str
    generated_at_utc: str
    strategy: dict[str, Any]
    universe: dict[str, Any]
    picks: list[dict[str, Any]]
    exits: list[dict[str, Any]]
    entry_rule: str
    data_vintage: dict[str, Any]
    llm_commentary: dict[str, Any] | None
    status: str                      # OK | NO_TRADE_DATA_FAILURE | NO_TRADE_HOLIDAY
    status_detail: str
    schema_version: str = SCHEMA_VERSION
    prev_snapshot_hash: str = GENESIS_HASH
    self_hash: str = ""

    def finalize(self) -> "Snapshot":
        payload = asdict(self)
        payload.pop("self_hash", None)
        self.self_hash = hash_payload(payload)
        return self

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, ensure_ascii=False, sort_keys=True)


def picks_dir(repo_root: Path) -> Path:
    return repo_root / "picks"


def list_snapshot_paths(repo_root: Path) -> list[Path]:
    return sorted(picks_dir(repo_root).glob("*.json"))


def load_snapshot(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def latest_hash(repo_root: Path) -> str:
    paths = list_snapshot_paths(repo_root)
    if not paths:
        return GENESIS_HASH
    return load_snapshot(paths[-1])["self_hash"]


def write_snapshot(repo_root: Path, snap: Snapshot, overwrite: bool = False) -> Path:
    """Write a snapshot to picks/<id>.json.

    Refuses to overwrite by default. A re-run on the same date is almost always
    a bug or a retry after a partial failure; silently replacing a snapshot that
    is already committed would destroy the property the whole record rests on.
    """
    out = picks_dir(repo_root) / f"{snap.snapshot_id}.json"
    if out.exists() and not overwrite:
        raise FileExistsError(
            f"snapshot already exists: {out}. Snapshots are append-only. "
            f"If the existing one was never committed, delete it explicitly."
        )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(snap.to_json() + "\n", encoding="utf-8")
    return out


def build_snapshot(
    repo_root: Path,
    snapshot_id: str,
    as_of_trading_date: str,
    config,
    picks: list[Pick],
    exits: list[dict[str, Any]],
    universe_info: dict[str, Any],
    data_vintage: dict[str, Any],
    llm_commentary: dict[str, Any] | None = None,
    status: str = "OK",
    status_detail: str = "",
) -> Snapshot:
    snap = Snapshot(
        snapshot_id=snapshot_id,
        as_of_trading_date=as_of_trading_date,
        generated_at_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        strategy={
            "name": config.strategy_name,
            "version": config.strategy_version,
            "config_hash": config.config_hash,
            "code_commit": git_commit_sha(repo_root),
            "cadence": config.cadence,
        },
        universe=universe_info,
        picks=[asdict(p) for p in picks],
        exits=exits,
        entry_rule=config.portfolio.entry_rule,
        data_vintage=data_vintage,
        llm_commentary=llm_commentary,
        status=status,
        status_detail=status_detail,
        prev_snapshot_hash=latest_hash(repo_root),
    )
    return snap.finalize()
