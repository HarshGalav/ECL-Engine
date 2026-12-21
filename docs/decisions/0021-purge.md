# 0021 — Client data purge

- Status: accepted
- Date: 2026-12-22

## Decision
`ecl purge` lists by default and deletes only when the client name is typed again. It deletes runs
whose manifest names the client, and an input folder only below `data/clients/`. Signed-off runs
are kept unless requested, because they may fall under a retention duty (TODO(verify) the period
that applies). The certificate lists each file and its SHA-256 and is written before deletion
starts, then marked complete or incomplete.

## Consequences
The certificate covers these folders on this machine only, and says so: not backups, copies, or
recoverable disk blocks.
