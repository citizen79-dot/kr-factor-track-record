# Changelog

Every change to the rules is dated here and applies **only to snapshots
generated after it**. Past snapshots are never regenerated.

A rule change with no entry here is indistinguishable from curve-fitting after
seeing the results. The entry is the point; write it before the change ships,
and say what prompted it.

Format: `## YYYY-MM-DD — strategy vX.Y.Z`, then what changed, why, and what it
affects going forward.

---

## Unreleased

- Repository scaffolded. No live snapshots yet; inception is the date of the
  first committed snapshot in `picks/`.

<!--
Template:

## 2026-11-07 — strategy v0.2.0

**Changed.** Raised the minimum 60-day ADTV from ₩1bn to ₩3bn.

**Why.** Three of the names selected in October traded under ₩500m on the entry
date, which makes the 10bp slippage assumption implausible for them.

**Effect.** Applies to snapshots dated 2026-11-07 onward. Snapshots before that
date were produced under v0.1.0 and are unchanged. The report's headline figures
now span two rule sets; `strategy.version` in each snapshot says which.
-->
