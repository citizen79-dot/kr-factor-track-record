"""When is a given date a decision date?

Cron cannot express "the last trading day of the month", and hard-coding a day
number silently skips a month whenever that date lands on a holiday - the kind
of failure that leaves a hole in the record with no error anywhere.

So the workflow fires every weekday and this module decides. The rule errs
toward acting: any of the last few weekdays of the month will do, and the first
one that succeeds claims the month. A month already claimed is never rebalanced
twice, because `has_snapshot_in_month` is checked before anything is written.

Missing a month entirely is still possible if every attempt fails. That is not
papered over: `expected_snapshots` lets the report state how many decision dates
should exist against how many do, so a gap is visible on the public page rather
than only in a log nobody reads.
"""

from __future__ import annotations

import calendar
from datetime import date, timedelta


def weekdays_in_month(year: int, month: int) -> list[date]:
    last = calendar.monthrange(year, month)[1]
    return [
        d for d in (date(year, month, i) for i in range(1, last + 1))
        if d.weekday() < 5
    ]


def is_decision_date(as_of: date, cadence: str, window: int = 3) -> bool:
    """Is `as_of` eligible to be this period's decision date?

    monthly - one of the last `window` weekdays of the month.
    weekly  - Friday.
    daily   - any weekday.
    """
    if as_of.weekday() >= 5:
        return False
    cadence = (cadence or "monthly").lower()
    if cadence == "daily":
        return True
    if cadence == "weekly":
        return as_of.weekday() == 4
    if cadence == "monthly":
        tail = weekdays_in_month(as_of.year, as_of.month)[-window:]
        return as_of in tail
    raise ValueError(f"unknown cadence: {cadence}")


def period_key(d: date, cadence: str) -> str:
    cadence = (cadence or "monthly").lower()
    if cadence == "monthly":
        return f"{d.year:04d}-{d.month:02d}"
    if cadence == "weekly":
        iso = d.isocalendar()
        return f"{iso[0]:04d}-W{iso[1]:02d}"
    return d.isoformat()


def expected_periods(start: date, end: date, cadence: str) -> list[str]:
    """Every period key between two dates, for the expected-vs-actual check."""
    out, seen = [], set()
    d = start
    while d <= end:
        k = period_key(d, cadence)
        if k not in seen and d.weekday() < 5:
            seen.add(k)
            out.append(k)
        d += timedelta(days=1)
    return out
