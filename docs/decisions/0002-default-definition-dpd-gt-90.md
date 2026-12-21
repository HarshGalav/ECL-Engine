# 0002 — Default definition: DPD > 90, comparison explicit in config

- Status: accepted (Tier 3 decision taken by the product owner on 2026-12-20)
- Date: 2026-12-21

## Context
The build prompt said "Stage 3: DPD ≥ default threshold (90)" but its PD buckets were
`[0, 1, 31, 61, 91]`, and RBI's NPA rule is "overdue for **more than** 90 days". The two
readings differ for loans at exactly 90 DPD and change what a reported default means.

## Options considered
1. DPD > 90 (91+). Matches RBI wording and the bucket edges; Stage 2 = 31–90 DPD, matching
   the RBI bank directions.
2. DPD ≥ 90. Slightly more conservative, but inconsistent with the NPA wording.

## Decision
Option 1 as the template default. `default_definition.comparison: gt|ge` and
`staging.stage2_comparison: gt|ge` make the operator explicit per client. Config validation
requires the last `pd.dpd_buckets` edge to equal the first default DPD, so the absorbing
bucket is always the default state.

## Consequences
A client using "≥ 90" sets `comparison: ge` and moves the last bucket edge to 90.

## References
RBI prudential norms on NPA classification ("overdue for more than 90 days"); Ind AS 109
B5.5.37 (default definition consistent with internal credit-risk management).
