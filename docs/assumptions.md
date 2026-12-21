# Modelling assumptions register

Read by the methodology-document generator: keep the table format (one row per assumption,
`|`-separated, no `|` inside cells). `Conservative?` is `conservative` (pushes ECL up or makes
a check stricter), `neutral`, or `not conservative` (known to push ECL down). `Verified` is `yes` only after a named owner has checked it.

| ID | Statement | Rationale | Conservative? | Owner | Verified |
| --- | --- | --- | --- | --- | --- |
| A-001 | Default is DPD > 90, NPA classes, restructured-impaired or written-off (ADR 0002) | Matches RBI NPA wording and bucket edges | neutral | Product owner | yes |
| A-002 | Stage 2 backstop is DPD > 30 | Ind AS 109 rebuttable presumption | neutral | Product owner | no |
| A-003 | Monthly DPD transitions are time-homogeneous within the estimation window (Markov) | Standard roll-rate assumption; macro adjustment adds time variation | neutral | Model developer | no |
| A-004 | EIR missing on the tape is derived from the contract rate (nominal annual, monthly compounding), ignoring fees | Tape has no fee data | neutral | Model developer | no |
| A-005 | Prepayment is independent of default and constant over life | Usual simplification; rate 0 gives the conservative answer | neutral | Model developer | no |
| A-006 | Regulatory rates and floors are best-recall placeholders until verified (ADR 0009) | No RBI text available to the developer | conservative | Product owner | no |
| A-007 | Synthetic data parameters are illustrative and not calibrated to any lender | Phase 0 test data | neutral | Model developer | yes |
| A-008 | Every loan was performing (bucket 0) at origination; SICR compares with a bucket-0 loan of the same segment and remaining term (ADR 0010) | No origination PD on tapes | neutral | Model developer | no |
| A-009 | Restructured loans are credit-impaired for 12 months after restructure_date (TODO(verify) RBI specified period) | Conservative placeholder | conservative | Product owner | no |
| A-010 | Collateral value falls at a configured annual rate by type (template vehicle 15%) and recovery takes a fixed time by type | No collateral-specific recovery history in the template | conservative | Model developer | no |
| A-011 | Macro effect is common to all segments (portfolio-level GLM) and reverts to TTC after 12 quarters plus 8 quarters glide (ADR 0011) | Short history | neutral | Model developer | no |
| A-012 | Workout LGD uses only defaults with a complete 24-month window; segment LGD is default-weighted | EBA/GL/2017/16 §150 | neutral | Model developer | no |
| A-013 | Default in month t occurs before that month's instalment, so EAD(t) = scheduled balance at start of month + accrued interest | Simplification. A loan reaching 91 DPD has already missed 3 to 4 instalments, so its true exposure is higher than scheduled: the backtest measures this (ead_actual vs ead_schedule). Changing it alters the reported number and needs product-owner approval | not conservative | Product owner | no |
| A-014 | Loans past contractual maturity but not closed have one month of remaining life | Avoids zero-life loans | neutral | Model developer | no |
