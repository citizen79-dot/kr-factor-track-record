"""The adapter your existing bot plugs into.

This is the ONLY seam between the screening logic and the track-record
machinery. Everything on the record side - snapshots, hashing, accounting,
reporting, publishing - depends on this interface and nothing else, so the
screener can be rewritten freely without touching the record, and the record
stays comparable across screener versions as long as `version` is bumped.

To port an existing bot: wrap whatever it already does in a subclass of
`Screener` whose `run()` returns `ScreenerOutput`. Do not move record logic
into the screener.

Three rules the screener must obey, because the record's credibility rests on
them and nothing downstream can check them for you:

1. Use no data timestamped after `as_of`. This includes "current" index
   membership, "current" shares outstanding, and restated fundamentals - all of
   which look innocent and all of which leak the future.
2. Be deterministic given (as_of, config). If a language model is in the loop,
   it is commentary, not selection. Anything that cannot be re-derived cannot
   be audited.
3. Raise on failure. Never return a short or empty list to paper over a data
   error: the pipeline records an explicit NO-TRADE entry for a failed run, and
   that honest gap is worth more than a quietly wrong pick.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date
from typing import Any


class ScreenerError(RuntimeError):
    """Raised when the screen cannot be computed for a date.

    The runner catches this and writes a NO_TRADE snapshot rather than a
    misleading one.
    """


@dataclass
class Candidate:
    ticker: str                       # 6-digit KRX code, e.g. "005930"
    name: str
    score: float                      # higher = more preferred
    market: str = "KOSPI"             # KOSPI | KOSDAQ
    ref_close: float | None = None    # close on as_of, for the audit trail
    factors: dict[str, float] = field(default_factory=dict)


@dataclass
class ScreenerOutput:
    candidates: list[Candidate]
    universe_size: int
    universe_definition: str
    data_vintage: dict[str, Any] = field(default_factory=dict)
    diagnostics: dict[str, Any] = field(default_factory=dict)


class Screener(ABC):
    name: str = "unnamed"
    version: str = "0.0.0"

    @abstractmethod
    def run(self, as_of: date, config) -> ScreenerOutput:
        """Return ranked candidates as of `as_of`, using only data <= `as_of`."""
        raise NotImplementedError
