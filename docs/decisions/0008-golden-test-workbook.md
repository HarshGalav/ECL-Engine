# 0008 — Golden test workbook with live Excel formulas

- Status: accepted (approach agreed with the product owner on 2026-12-20)
- Date: 2026-12-21

## Context
The golden test must match hand-calculated ECL to ₹1. Expected values must be worked out
apart from the engine code, or the test only checks the code against itself.

## Decision
`tests/golden/golden_ecl.xlsx` holds 20 hand-built loans covering edge cases (Stage 1/2/3,
short remaining life, bullet, revolving with CCF, prepayment, zero collateral, POCI,
floored PD, ...). Inputs (PD term structure, LGD, EIR, schedule) are fixed in the
workbook, and per-loan ECL is computed by **live Excel formulas** the reviewer can audit
cell by cell. The test evaluates those formulas with the `formulas` package (dev-only
dependency) and compares with the engine's ECL for the same injected parameters.
The workbook is generated once by `tests/golden/build_golden.py`, which writes formulas
only (never computed values), and is then committed and reviewed by the product owner.

## Consequences
Adds `formulas` as a dev dependency. Any change to the workbook needs review.

## References
SR 11-7 (independent replication as a validation technique).
