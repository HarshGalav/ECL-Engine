# 0009 — Regulatory tables filled with best-recall values, flagged unverified

- Status: accepted (Tier 3 decision taken by the product owner on 2026-12-20)
- Date: 2026-12-21

## Context
IRACP rates, RBI bank floors, the 0.03% PD floor and backstop LGDs are regulatory numbers
the engine must not invent. Runs still need values to work end to end.

## Options considered
1. Best-recall values with sources, `verified: false`, banner on every report. **Chosen.**
2. Nulls; runs needing them stop.
3. Obviously fake values.

## Decision
Option 1. Each value carries `source`, `confidence` (high/medium/low) and an optional note
with `TODO(verify)`. A table can only be marked verified with `verified_by` and
`verified_on`. Every report and the manifest list each unverified value.

## Consequences
Outputs are usable for testing and demonstration now; they must not be relied on for
client reporting until the tables are verified against the RBI text. The RBI bank floor
table has **low** confidence and must be copied from the Annex of the final directions.
