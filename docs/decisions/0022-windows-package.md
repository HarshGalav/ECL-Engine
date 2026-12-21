# 0022 — Windows package with PyInstaller

- Status: accepted
- Date: 2026-12-22

## Decision
A one-folder PyInstaller build (new development dependency, group `build`). One-folder starts
faster than one-file and does not unpack to a temporary folder. The build records its git commit,
and the manifest reports that commit; a build from uncommitted code needs `--allow-dirty`. CI
builds on Windows and runs `packaging/smoke_test.sh`.

## Consequences
The folder is about 290 MB on macOS. The program is not code-signed, so Windows SmartScreen may
warn on first start.
