"""Verification that the snapshot chain has not been rewritten.

Run by CI on every push. If this fails, the track record is no longer evidence
of anything and the failure must be explained publicly rather than fixed
quietly - which is the entire point of running it in CI where the result is
visible to anyone reading the repo.
"""

from __future__ import annotations

import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

from .snapshot import (
    GENESIS_HASH,
    hash_payload,
    list_snapshot_paths,
    load_snapshot,
)


@dataclass
class IntegrityIssue:
    snapshot_id: str
    kind: str
    detail: str


def verify_chain(repo_root: Path) -> list[IntegrityIssue]:
    """Recompute every snapshot hash and check the prev-hash links."""
    issues: list[IntegrityIssue] = []
    prev = GENESIS_HASH

    for path in list_snapshot_paths(repo_root):
        snap = load_snapshot(path)
        sid = snap.get("snapshot_id", path.stem)

        stored = snap.get("self_hash", "")
        payload = {k: v for k, v in snap.items() if k != "self_hash"}
        recomputed = hash_payload(payload)
        if stored != recomputed:
            issues.append(
                IntegrityIssue(
                    sid,
                    "self_hash_mismatch",
                    f"stored={stored[:23]}... recomputed={recomputed[:23]}... "
                    f"(the file's contents changed after it was written)",
                )
            )

        if snap.get("prev_snapshot_hash") != prev:
            issues.append(
                IntegrityIssue(
                    sid,
                    "broken_link",
                    f"prev_snapshot_hash={snap.get('prev_snapshot_hash', '')[:23]}... "
                    f"but previous snapshot hashes to {prev[:23]}...",
                )
            )

        if path.stem != sid:
            issues.append(
                IntegrityIssue(sid, "filename_mismatch", f"file is {path.name}")
            )

        # Link on the RECOMPUTED hash, not the stored one. Editing one snapshot
        # then breaks every link after it rather than only that file's own hash,
        # so a reader sees the full extent of what was touched instead of a
        # single isolated mismatch that could be waved off as a glitch.
        prev = recomputed

    return issues


def verify_committed_before_outcome(repo_root: Path) -> list[IntegrityIssue]:
    """Check that each snapshot's git commit is not later than its entry date.

    A snapshot committed after the market it refers to has already traded is not
    out-of-sample, whatever it claims. This catches backfilled files.
    """
    issues: list[IntegrityIssue] = []
    for path in list_snapshot_paths(repo_root):
        snap = load_snapshot(path)
        sid = snap.get("snapshot_id", path.stem)
        try:
            out = subprocess.run(
                ["git", "log", "--diff-filter=A", "--format=%aI", "--", str(path)],
                cwd=repo_root,
                capture_output=True,
                text=True,
                timeout=15,
            )
            first_commit = out.stdout.strip().splitlines()
            if not first_commit:
                issues.append(
                    IntegrityIssue(sid, "uncommitted", "no commit adds this file yet")
                )
                continue
            added_at = first_commit[-1][:10]
            if added_at > sid:
                issues.append(
                    IntegrityIssue(
                        sid,
                        "late_commit",
                        f"snapshot dated {sid} was first committed on {added_at}",
                    )
                )
        except Exception as exc:  # pragma: no cover - git unavailable
            issues.append(IntegrityIssue(sid, "git_error", str(exc)[:200]))
    return issues


def render_report(issues: list[IntegrityIssue]) -> str:
    if not issues:
        return "PASS - snapshot chain intact, no snapshot committed after its entry date.\n"
    lines = [f"FAIL - {len(issues)} integrity issue(s):", ""]
    for i in issues:
        lines.append(f"  [{i.kind}] {i.snapshot_id}: {i.detail}")
    return "\n".join(lines) + "\n"
