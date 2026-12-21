# 0003 — Prepayment enters once; transition matrix conditional on survival

- Status: accepted
- Date: 2026-12-21

## Context
The prompt estimates a roll-rate matrix from the tape and separately applies a prepayment
rate in EAD. If closures (prepayments, maturities) are inside the matrix as an exit state
*and* prepayment also reduces EAD, attrition is counted twice and ECL is understated.

## Options considered
1. Matrix with an absorbing "closed" state; no separate prepayment. Mixes contractual
   maturity (already in the amortisation schedule) with behavioural prepayment.
2. Matrix estimated only on loan-months observed at both month-ends (closures excluded
   from the denominator), so P is conditional on the loan still being on book; prepayment
   applied once as an explicit survival factor `S_prepay(t) = (1 - p_m)^(t-1)`, with
   `p_m = 1 - (1 - prepayment_rate_annual)^(1/12)`. **Chosen.**

## Decision
Option 2. Per month t: expected loss = `PD_marg(t) × S_prepay(t) × LGD × EAD(t) × DF(t)`,
with `EAD(t)` the *scheduled* balance (contractual amortisation) plus accrued interest.
`S_prepay` is shown as its own column in the workings so a reviewer can see its effect;
setting the rate to 0 gives the conservative no-prepayment answer.

## Consequences
Transparent and separately sensitisable. Assumes prepayment is independent of default
(assumption A-005), which is the usual simplification.

## References
EBA/GL/2017/16 §5 (treatment of exits from the portfolio); Big 4 IFRS 9 implementation
notes on behavioural life and prepayment.
