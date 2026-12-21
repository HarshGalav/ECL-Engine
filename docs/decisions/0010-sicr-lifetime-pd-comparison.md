# 0010 — SICR lifetime-PD test without origination PDs on the tape

- Status: accepted
- Date: 2026-12-22

## Context
Ind AS 109 compares the risk of default over the remaining life now with the risk
expected at initial recognition. Loan tapes rarely carry an origination PD, and a naive
comparison of "lifetime PD now" with "lifetime PD at origination over the full term" is
biased: as a loan ages its remaining-life PD falls, so deterioration is hidden.

## Options considered
1. Require an origination PD column. Most clients cannot supply it.
2. Reconstruct origination PD over the *original* term. Maturity effect hides SICR.
3. Compare current lifetime PD for the remaining term with the lifetime PD that a
   performing (bucket 0) loan of the same segment would have over the *same remaining
   term*, i.e. origination credit quality projected over the remaining life. **Chosen.**

## Decision
Option 3, using the scenario-weighted (forward-looking) curves. Both thresholds must be
exceeded: `current > relative × reference` **and** `current − reference > absolute`
(template 2× and 50 bps). With roll-rate PDs the only loan-level differentiation is the DPD
bucket, so in practice this trigger fires for loans in the 1–30 DPD bucket when the bucket
PD is materially higher; the loan-level scorecard (Phase 5) gives a richer test.

## Consequences
Assumes all loans were originated in bucket 0 (performing), which holds for originated
loans; purchased or POCI loans are flagged separately. Recorded as assumption A-008.

## References
Ind AS 109 5.5.9, B5.5.11–B5.5.13; IFRS 9 implementation notes (Big 4) on maturity effects.
