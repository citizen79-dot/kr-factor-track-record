# Setting the record running

Everything up to the last step is reversible. The last step is not.

## Prerequisites

- A **public** GitHub repository. Private makes the commit timestamps worthless
  as evidence, which is the only thing this record actually claims.
- A **classic** personal access token with `repo` scope and **no expiration**,
  stored as the secret `TR_PAT`. Fine-grained tokens cap at a year and will
  expire mid-run; see the note in `.github/workflows/signal.yml` for why the
  default `GITHUB_TOKEN` is not enough.
- A **DART API key** from https://opendart.fss.or.kr, stored as the secret
  `DART_API_KEY`.
- GitHub Pages set to deploy from GitHub Actions.

## Cold start

```bash
pip install -r requirements.txt
export DART_API_KEY=...            # PowerShell: $env:DART_API_KEY="..."

# 1. Collect. The first run reaches back ~700 days and takes a while.
python scripts/fetch_data.py --as-of 2026-09-30 --force-fundamentals

# 2. Look at the picks without writing anything.
python scripts/run_signal.py --as-of 2026-09-30 --dry-run

# 3. Sanity-check the output by hand before going further:
#    - roughly 20 names, recognisable, spread across sectors
#    - n_eligible in the hundreds, not tens
#    - no single factor dominating every pick
```

Step 2 writes nothing and can be repeated as often as you like. If the picks
look wrong, fix the screen and run it again; nothing is on the record yet.

## Inception — the irreversible step

```bash
python scripts/run_signal.py --as-of 2026-09-30 --force
# fill in the TBDs in README.md and METHODOLOGY.md
git add picks prices README.md METHODOLOGY.md
git commit -m "inception: 2026-09-30"
git push
```

That commit timestamp is the start of the record and cannot be chosen twice.
Do it only once step 3 has convinced you.

## Then

Dispatch both workflows manually once and confirm they go green. After that,
leave it alone for four weeks and check the Actions tab weekly — bugs that
surface in the first month are the ones that would otherwise run for two years.

## Data sources, and why these

| Need | Source | Why |
|---|---|---|
| Universe, market cap, traded value | FinanceDataReader | One call returns the whole listing with everything the liquidity screen needs |
| Price history | FinanceDataReader | Same library, no extra dependency |
| Filed statements | DART (OpenDART) | Statutory, free, API-key authenticated, and carries filing dates |
| Benchmark | FinanceDataReader (`KS11`) | Same source as prices, so no second failure mode |

pykrx was tested and rejected. KRX has moved listings and fundamentals behind a
login whose password it forces you to rotate; only a legacy single-ticker price
endpoint still answers unauthenticated. A rotating password is not something
that survives two years of inattention.

## Quotas

DART limits requests per key per day. The pipeline stays well inside it by
fetching fundamentals only on decision dates and only for names that already
clear the liquidity screen — several hundred requests a month rather than
thousands a day. A cold start is the heaviest run there is. If the quota is
ever exhausted the collector logs a warning and the screen falls back to the
last statements on file, rather than failing the run.
