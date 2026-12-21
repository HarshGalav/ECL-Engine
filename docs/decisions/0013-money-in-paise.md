# 0013 — Money stored as integer paise per loan

- Status: accepted
- Date: 2026-12-22

## Context
Constraint 8: float64 inside maths, `Decimal` or integer paise at the report boundary,
rounding only at presentation. Constraint 2: byte-identical outputs.

## Decision
Loan-level ECL and gross carrying amount are converted once, at the engine boundary, to
integer paise (round half away from zero). Every total (segment, stage, portfolio,
waterfall) is an integer sum of those paise, so totals are exact and independent of
summation order. Rupee formatting happens only in reports.

## Consequences
Per-loan rounding to the paisa is at most ₹0.005 per loan and averages to zero; it is far
below presentation precision (rupees, lakhs, crores). The golden test compares unrounded
loan ECL to the workbook (tolerance ₹1) and passes to four decimals.
