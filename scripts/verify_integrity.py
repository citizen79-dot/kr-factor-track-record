#!/usr/bin/env python3
"""Verify the snapshot chain. Exits non-zero on any problem.

Anyone can clone the repository and run this. That is the point.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from trackrecord.record.integrity import (  # noqa: E402
    render_report, verify_chain, verify_committed_before_outcome,
)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-commit-check", action="store_true",
                    help="skip the git-date check (for use before the commit exists)")
    args = ap.parse_args()

    issues = verify_chain(REPO_ROOT)
    if not args.skip_commit_check:
        issues += [
            i for i in verify_committed_before_outcome(REPO_ROOT)
            if i.kind != "uncommitted"
        ]

    sys.stdout.write(render_report(issues))
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
