# 0014 — Movement waterfall: sequential counterfactual attribution

- Status: accepted
- Date: 2026-12-22

## Context
The waterfall must reconcile opening to closing ECL exactly, and each step must mean
something a risk committee can act on. Attribution is order-dependent; the order must be
fixed and documented.

## Options considered
1. Pure loan-category split (new / derecognised / continuing). Reconciles but does not
   explain *why* continuing loans moved.
2. Shapley-style averaging over orders. Order-independent but expensive (2^k re-runs) and
   hard to explain.
3. Fixed-order sequential counterfactuals on continuing loans. **Chosen.**

## Decision
Loans are split by category: write-off (flagged written off between the two reporting
dates), derecognised (in the prior run, absent now), new (absent in the prior run), and
continuing. For continuing loans model ECL is recomputed at four levels:

| Level | Loan data | Stage | Parameters (config, PD TTC, LGD) | Macro (multipliers, weights) |
| --- | --- | --- | --- | --- |
| E0 | prior | prior | prior | prior |
| L_a | current | prior | prior | prior |
| L_b | current | current | prior | prior |
| L_c | current | current | current | prior |
| L_d | current | current | current | current |

Steps: exposure & ageing = L_a − E0; stage transfers = L_b − L_a, split by transfer type
(1→2, 2→3, 1→3, cures 2→1, 3→2, 3→1); parameter changes = L_c − L_b; macro & scenario
changes = L_d − L_c. Prior parameters are reloaded from the prior run folder (archived
config, saved full PD curves including TTC, macro multipliers, LGD table). Floor top-ups and
overlays are separate steps. All amounts are integer paise, so steps telescope exactly; the
code asserts `opening + Σ steps == closing`.

When the macro effect cannot be separated (e.g. a run without macro multipliers, or
different scenario names) it is reported inside parameter changes and a note is written to
the manifest. Segments without a prior curve use the current weighted curve (noted).

## Consequences
Per-loan contributions to every step are written to `waterfall_loans.parquet`, so any
step can be traced to loans. The order (exposure → stage → parameters → macro) is a
judgement: changing it moves amounts between steps but never breaks reconciliation.

## References
IFRS 7.35H–35I (reconciliation of the loss allowance); BCBS (2015) principle 8 (disclosure).
