# Porting the existing bot into this scaffold

The existing Telegram bot already does the hard part: it decides what to buy.
What it does not do is leave evidence. This scaffold is the evidence layer, and
the port is mostly deletion.

## The one seam

Everything the record needs arrives through a single interface,
`src/trackrecord/screener/base.py`:

```python
class MyScreener(Screener):
    name = "kr-value-momentum"
    version = "1.0.0"

    def run(self, as_of: date, config) -> ScreenerOutput:
        ...
        return ScreenerOutput(
            candidates=[Candidate(ticker=..., name=..., score=..., market=...,
                                  ref_close=..., factors={...})],
            universe_size=...,
            universe_definition="...",
            data_vintage={"price_asof": "...", "n_tickers": ...},
        )
```

Then point `build_screener()` in `scripts/run_signal.py` at it. Nothing else
changes.

## What moves, what stays, what goes

| In the current bot | Where it goes |
|---|---|
| Universe construction, filters, factor computation, ranking | `MyScreener.run()` |
| Claude API commentary | Out of the selection path — see below |
| yfinance / data fetching | Replaced by `PriceStore`; the screen reads the vendored store |
| SQLite state | Deleted. `picks/` is the state, and it is public |
| Railway hosting | Deleted. GitHub Actions runs it for free |
| Telegram delivery | Optional. Keep it as a notifier if it is useful |

Three of those are deletions, and that is the point: SQLite on Railway is a
private database on a host that bills a card and can lapse. Neither survives two
years of inattention, and neither is auditable by anyone else.

## The three rules the screener must obey

**1. Nothing dated after `as_of`.** Not just prices. Current index membership,
current shares outstanding, and restated fundamentals all leak the future while
looking perfectly innocent. If the bot calls anything that returns "the latest"
of something, that call has to be re-examined.

**2. Deterministic given `(as_of, config)`.** Run it twice, get the same picks.
This is where the Claude API call has to come out of the selection path. A pick
that cannot be re-derived cannot be audited, and one unauditable step
contaminates the whole record.

The commentary is still worth keeping — just generate it *after* selection, from
picks the rules already made, and store it under `llm_commentary`. Doing it that
way also leaves a genuinely interesting question open for later: score the
commentary separately and find out whether it had any predictive content. That
is a second, more original track record, and almost nobody has one.

**3. Raise, don't degrade.** If data is missing, raise `ScreenerError`. The
runner writes a `NO_TRADE` snapshot recording the failure. Returning a short list
to keep the run green is the one thing that quietly destroys the record — a
missing date and a deleted bad call look identical from outside.

## Porting checklist

- [ ] Screen logic moved into a `Screener` subclass; `name` and `version` set
- [ ] Every "latest"-style data call audited for look-ahead
- [ ] LLM call moved after selection, output stored in `llm_commentary`
- [ ] `config/strategy.yaml` filled in with the bot's real parameters
- [ ] `run()` returns identical picks on two consecutive runs for a fixed date
- [ ] `python -m pytest tests -q` passes
- [ ] Cold-start price fetch run once, `prices/` committed
- [ ] Transaction tax rates in the config verified against current KRX rules
- [ ] `TR_PAT` secret created; both workflows dispatched manually once
- [ ] First real snapshot committed — this is inception, and it cannot be redone
