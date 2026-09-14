# Methodology

These rules are fixed **before** they are applied. This document is committed to
a public repository, and every subsequent change to it is dated in
[CHANGELOG.md](CHANGELOG.md) and applies only to picks generated after that
date. Past snapshots are never regenerated.

That is the whole claim this record makes. It is not a claim about returns.

---

## 1. What this record is, and is not

**Is:** a forward-only log of stock selections produced by a published,
deterministic rule set, timestamped by public commits made before the relevant
market opened, marked to market with published cost assumptions.

**Is not:** a backtest, an investment recommendation, a managed account, or
evidence of skill. No real money is committed. Every figure describes a
simulated portfolio.

The record begins on the inception date in the README. Nothing before it counts,
because nothing before it was committed in advance.

## 2. Why these rules and not better ones

Every parameter below either comes from published research or is a plain
convention. None was chosen because it performed well in a backtest.

This is a real constraint and it costs real performance. It is accepted because
of an asymmetry: a reader cannot verify that a threshold was *not* tuned. If the
selection rule contained a dozen numbers of our own choosing, a good result
would be indistinguishable from a fitted one, and the honesty of the recording
machinery could not rescue it. Rules that were never ours to tune are the only
version of this claim that survives a sceptical reader.

Concretely, it means no parameter sweeps, no "we tried 6 months and 12 months",
no thresholds that appeared because they improved a chart.

## 3. Decision timing

| | |
|---|---|
| Decision date | one of the last three weekdays of each month, after the 15:30 KST close |
| Data cut-off | prices and fundamentals published on or before the decision date |
| Entry / exit | the **open** of the next trading session |
| Cadence | monthly rebalance to equal target weights |

The screen observes a closing price it could not have traded at. Filling at that
close would be a look-ahead error worth several percent a year, so every fill is
at the next session's open.

The three-day window exists because a rule pinned to one specific date loses an
entire month whenever that date is a holiday. The first of the three that
succeeds claims the month; a month already claimed is never rebalanced twice.

`scripts/verify_integrity.py` checks each snapshot's first commit date against
its own date and fails if a snapshot was committed late. A snapshot written
after the next session opened is not out-of-sample, whatever it claims.

## 4. Universe

Constructed from the KRX listing on each decision date and stored in
`prices/universe/`, so membership as it stood that day stays recoverable.
Filters, all evaluated with data available on the decision date:

- KOSPI and KOSDAQ common shares
- Close ≥ ₩1,000
- 60-day average daily traded value ≥ ₩1bn
- At least 200 traded sessions in the last 260, so the formation window is real
  rather than forward-filled
- Excluded: ETFs, ETNs, REITs, SPACs, preferred shares, and names carrying KRX
  administrative designations (관리종목, 투자주의환기종목, 거래정지)

Delisted names stay in the stored universe snapshots for the dates on which they
were listed. This is what keeps survivorship bias out: a screen re-run today
against today's listing would never see them.

## 5. Selection

Three factors, each ranked cross-sectionally into a percentile, then averaged
with **equal weight**. The top 20 by composite are held.

| Factor | Measure | Source |
|---|---|---|
| Momentum | cumulative return over 12 months, skipping the most recent month | Jegadeesh & Titman (1993); the skip avoids short-term reversal |
| Value | book-to-price and earnings-to-price from filed equity and net income over market cap | Fama & French (1992) |
| Profitability | gross profits ÷ total assets, from filed statements | Novy-Marx (2013), the paper's own measure |

Equal factor weighting is the choice that cannot be tuned. Any other weighting
is a set of free parameters a reader would be right to distrust.

**Ratio construction.** Every input comes from a filed financial statement, not
from an exchange-published summary ratio. Book-to-price is total equity over
market capitalisation; earnings-to-price is net income over market
capitalisation; gross profitability is (revenue − cost of sales) over total
assets.

Built this way rather than as 1/PBR and 1/PER, these behave correctly across
the whole cross-section. The two are identical arithmetic for a profitable
company and very different for the rest: 1/PER explodes as earnings approach
zero and flips sign on a loss, while E/P passes smoothly through zero and
leaves loss-makers at the bottom of the ranking, which is where a value screen
should put them.

Using filed statements also removes a substitution that a summary feed would
have forced. Novy-Marx (2013) argues specifically for gross profits over total
assets and specifically *against* bottom-line measures such as ROE; cost of
sales appears in filed statements, so the paper's own measure is used rather
than a proxy for it.

**Reporting period.** Fundamentals come from **annual reports only** — the most
recent one filed as of the decision date, walking back up to three years.

This is a correctness requirement, not a preference. Gross profitability and
earnings yield place a flow (revenue, net income) over a stock (assets, market
cap), so the flow must span the same period for every company being ranked
against each other. Companies file on their own schedules: in any given month
one firm's most recent filing is a first quarter, another's a half year, a
third's last year's annual. Using whatever each filed most recently would
divide three months of revenue for one company and twelve for the next by a
balance-sheet figure that is a point-in-time stock either way — and the
resulting ranking would measure reporting cadence, not profitability, with no
error raised and entirely plausible numbers.

Annual data is also what the source papers use. Fama & French match formation
to the prior fiscal year specifically to guarantee the accounts were already
public; here the filing receipt date settles that directly, so no approximate
lag is applied.

**Completeness.** A name must have every factor to be scored. Ranking on
whatever happens to be available would quietly favour names with the best data
coverage — not a factor anyone intended to bet on.

**A language model does not select stocks.** Where commentary appears, it is
generated after selection from picks the rules already made, and stored
separately under `llm_commentary`. A selection step that cannot be re-derived
from the same inputs cannot be audited. Storing the commentary separately also
leaves a second question open for later: whether it had any predictive content
of its own.

## 6. Portfolio construction

- 20 positions, equal weight
- Whole shares only; residual cash is carried and earns nothing
- Long only, no leverage, no shorting, no derivatives
- Fewer than 20 qualifying names means the remainder is held in cash
- Notional capital: ₩100,000,000, fixed at inception

## 7. Costs

Charged on traded notional at each fill:

| Component | Rate | Side |
|---|---|---|
| Brokerage commission | 1.5 bp | both |
| Slippage assumption | 10.0 bp | both |
| Securities transaction tax | 15.0 bp | sell only |

The tax rate is the one in force at inception; Korean transaction taxes have
been revised repeatedly, and any change is a dated CHANGELOG entry applied
forward.

Slippage is an **assumption, not a measurement**. Nothing here was traded, so
market impact is unobservable. A reader who disagrees can recompute the entire
record from `prices/` and `picks/` under their own number.

## 8. Benchmark

KOSPI price index, on the same cost-free basis, indexed to 100 at inception. The
headline figure is excess return; absolute return alone says more about the
Korean market than about the strategy.

Dividends are excluded from both sides. This understates both, and biases the
comparison only to the extent the portfolio's dividend yield differs from the
index's — which is not measured here.

## 9. Point-in-time data

Two stores exist for one reason: the sources only ever describe the present.

`prices/universe_YYYY.csv` holds one snapshot per day of the entire KRX
listing — every name, its market, close, traded value, market cap and shares
outstanding. The listing service reports today and has nothing to say about any
past date, so a screen rebuilt later from a fresh listing would never see a
company that has since delisted. Writing a snapshot daily and never touching it
again is what converts a present-tense source into a historical record, and it
is the only defence against survivorship bias that actually works.

`prices/fundamentals_YYYY.csv` holds filed financial statements as collected,
with the reporting period recorded on every row. A later filing is a new row,
never an edit, so the question asked at decision time — what had actually been
filed by this date — has an exact answer.

This is the part that cannot be bought later. Vendors restate: a book value
pulled today for a date two years ago reflects today's restated accounts and
today's view of which companies still exist. Ranking on restated numbers and
calling the result out-of-sample is the most common way a factor study misleads
itself without anyone intending it. Collecting forward costs nothing now and
cannot be reconstructed retroactively at any price.

Prices that a vendor later revises are logged to `reports/restatements.log` and
**not** applied. A price that changed after the fact is either a corporate
action or a vendor error, and both need a decision rather than silent
absorption.

## 10. Integrity

Each snapshot embeds the SHA-256 of the previous one. Editing any historical
snapshot breaks its own hash and every link after it, and `integrity.yml` runs
the check on every push, weekly, and on any clone.

This is not proof of honesty — the author controls the repository. It converts a
silent retroactive edit into one requiring a rewrite and force-push of public
history, visible in the reflog and in anyone's existing clone. The commit
timestamps are the real witness; the hash chain makes tampering noisy.

## 11. Failure handling

A run that cannot produce a valid screen writes a `NO_TRADE` snapshot recording
the reason, and the portfolio holds its existing positions. It never writes
nothing.

A missing date would be indistinguishable from a deleted bad call. An explicit
failure record is not. The report page publishes the count of no-trade
snapshots, and the number of rebalance periods recorded against the number
expected, alongside the returns.

## 12. Known limitations

Stated here so a reader does not have to find them:

1. **Sample size.** Significance takes years. The report publishes a confidence
   interval around the Sharpe ratio for this reason, and it is wide.
2. **No market impact.** Fills assume the open was available in size. At ₩100m
   across 20 liquid names that is plausible; it would not be at ₩10bn.
3. **Consolidated statements are preferred** where filed, and the separate
   statement is used otherwise. The two are not perfectly comparable across
   companies.
4. **Annual accounting data is stale by construction**, by up to roughly
   fifteen months for a company that has just filed. This is the cost of the
   comparability requirement in §5, paid deliberately.
5. **Fundamentals are as-reported, not as-restated**, which is the correct
   choice for point-in-time honesty but means the occasional accounting error
   stays in the record.
6. **Traded value before enough daily snapshots exist** is approximated as
   close × volume from price history, rather than the exchange's own figure.
   The two differ slightly; only names sitting exactly on the liquidity
   threshold could be affected.
7. **No dividends**, per §8.
8. **Single market, single regime.** Whatever this record shows, it will not
   have been tested across regimes.
9. **Author controls the repository.** See §10 for what does and does not
   follow.
10. **Survivorship before inception.** Bars are collected forward from
   inception; names delisted before inception were never in the store.
