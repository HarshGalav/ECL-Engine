# 0006 — Measures for byte-for-byte reproducibility

- Status: accepted
- Date: 2026-12-21

## Context
Constraint 2 requires identical outputs for identical inputs, config and code. Threats:
parallel float reductions whose order varies; hash-ordered dictionaries/sets in outputs;
timestamps inside xlsx/docx/pdf metadata; run ids inside outputs.

## Decision
- Sort deterministically (by `loan_id`, `snapshot_date`, etc.) before every aggregation;
  totals that reach reports are summed in `Decimal` in sorted order.
- Outputs never contain run ids or wall-clock times; those live only in `manifest.json`,
  which is excluded from the output hash set.
- xlsx/docx/pdf core properties (created/modified) are pinned to the reporting date;
  PDF generation uses reportlab's `invariant=1` mode.
- Parquet written with fixed compression and no statistics.
- All randomness uses `numpy.random.SeedSequence` from seeds recorded in the manifest.

- Joins do not keep row order, and Polars' parallel float sums can differ in the last bit
  with row order or thread count. Sort after a join and before a float sum
  (`group_by(..., maintain_order=True)` on sorted rows). A slow test compares outputs
  run with 1 and 8 threads. (Added 2026-12-22, after workout LGD, backtest recoveries
  and PSI were found summing unsorted rows.)

## Consequences
`ecl verify` can compare SHA-256 hashes directly. A library upgrade may change bytes; it
also changes the lockfile hash in the manifest, which explains the difference.

## References
SR 11-7 (reproducibility of model output); reproducible-builds.org practices.
