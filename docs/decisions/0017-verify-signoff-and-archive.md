# 0017 — Self-contained run archive, verification and sign-off rules

- Status: accepted
- Date: 2026-12-22

## Context
`ecl verify` must reproduce a run months later without the original folders. Copying raw
inputs would also copy the personal data that intake drops (hard constraint 5).

## Decision
- The run folder archives the config, regulatory files, exception sign-off, assumptions, ADR
  index, change log and the parts of the prior run that the waterfall needs.
- Input files with personal-data columns are archived as Parquet without those columns. XLSX
  files are always converted, because other sheets are not inspected. The manifest records the
  SHA-256 of the original file and of the archived copy.
- `ecl verify` reports three things separately: files changed since the run, outputs that do
  not reproduce, and report files that do not reproduce. It warns when the code differs.
- `ecl signoff` needs a report pack and unchanged files, refuses a second sign-off, and
  refuses a reviewer whose name equals the operator's login. That last check is only a guard:
  the operator is a login and the reviewer a typed name, so it does not prove four eyes.
- After sign-off, `ecl report` and `ecl explain` refuse to change the run.

## Consequences
Run folders are larger (inputs are copied) and contain loan-level data, so they are
git-ignored and need the same access control as the inputs.
