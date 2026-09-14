# Korean Equity Factor Composite — Live Track Record

A systematic factor screen for Korean equities that publishes every selection
**before** the market it refers to opens, then marks itself to market in public.

**[→ Live report](https://USERNAME.github.io/REPO/)** · [Methodology](METHODOLOGY.md) · [Raw picks](picks/) · [Prices](prices/)

| | |
|---|---|
| Inception | `TBD — set on the first committed snapshot` |
| Cadence | Monthly, at the month's last trading session |
| Universe | KOSPI + KOSDAQ, liquidity filtered |
| Data | FinanceDataReader (listing, prices) · DART (filed statements) |
| Factors | 12-1 momentum, value (B/P + E/P), gross profitability |
| Positions | 20, equal weight, long only |
| Benchmark | KOSPI |
| Capital | ₩100,000,000 notional, simulated |

---

## Why this exists

Anyone can show a backtest. A backtest is a claim about a dataset the author
already saw. This repository makes a different claim: the picks were committed
in public before the outcome was knowable, under rules published in advance,
and the arithmetic can be reproduced by anyone who clones the repo.

That is a smaller claim than "this strategy works." It is the only kind a record
like this can support, and it is the one worth making.

The rules follow from that. Every parameter comes from published research or is
a plain convention — 12-1 momentum from Jegadeesh & Titman (1993), book-to-price
from Fama & French (1992), gross profits over assets from Novy-Marx (2013),
equal weighting because it is the one choice that cannot be tuned. A reader
cannot verify that a threshold was not fitted, so the only durable answer is to
use thresholds that were never ours to fit.

Factor inputs come from filed financial statements rather than published summary
ratios, which is what makes the profitability measure the one Novy-Marx actually
argues for instead of a substitute, and what lets every figure carry the
reporting period it came from.

## How it works

```
Weekdays 16:37 KST ─ fetch_data.py ──→ prices/universe_YYYY.csv      (daily snapshot)
                                    ├→ prices/ohlcv_YYYY.csv         (append-only)
                                    └→ prices/fundamentals_YYYY.csv  (month-end only)
                   └ run_signal.py ──→ picks/YYYY-MM-DD.json         (month-end only,
                                                                      hash-chained)
                                          │
                                          │  committed & pushed before the next open
                                          ▼
Daily 17:43 KST ── run_evaluate.py ──→ docs/index.html          (derived, rebuildable)
                                     └→ docs/data/record.json

Every push     ── verify_integrity.py → fails CI if any snapshot changed
```

Two properties do the work:

**Signal generation and evaluation are separate programs.** The evaluator reads
committed snapshots and committed prices and writes only derived files. It
cannot influence what was picked, so a bug in it can be fixed and the report
regenerated without touching the record.

**Snapshots are append-only and hash-chained.** Each embeds the SHA-256 of the
one before it. Editing any historical file breaks its own hash and every link
after it, and CI checks this on every push.

## Reproducing the numbers

```bash
git clone https://github.com/USERNAME/REPO && cd REPO
pip install -r requirements.txt

python scripts/verify_integrity.py       # chain intact? nothing committed late?
python scripts/run_evaluate.py --no-fetch  # rebuild the report offline
python -m pytest tests -q
```

`--no-fetch` uses only what is committed. If the rebuilt report differs from the
published one, something is wrong and you should not trust the published one.

## Repository layout

| Path | Contents | Mutable? |
|---|---|---|
| `picks/` | One JSON snapshot per decision date | **Never** |
| `prices/universe_*.csv` | Daily snapshot of the whole KRX listing | Append only |
| `prices/ohlcv_*.csv` | Price history, one CSV per year | Append only |
| `prices/fundamentals_*.csv` | Filed financial statements, as collected | Append only |
| `config/strategy.yaml` | The rules. Hashed into every snapshot | Versioned |
| `src/trackrecord/` | Record machinery | Yes |
| `src/trackrecord/screener/` | Selection logic | Versioned |
| `docs/`, `reports/` | Generated report | Rebuilt each run |

## Status and caveats

Simulated portfolio; no capital is at risk. Past performance does not predict
future returns. Read [§10 of the methodology](METHODOLOGY.md#10-known-limitations)
before drawing any conclusion from the numbers — in particular, a record of this
length cannot distinguish skill from luck, and the report page says so on its
face.

## Licence

MIT for the code. The record itself — `picks/` and `prices/` — is published as
data; cite it if you use it.
