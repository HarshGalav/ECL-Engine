# 0024 — Local Streamlit review screen

- Status: accepted
- Date: 2026-12-22

## Decision
`ecl review` starts Streamlit (optional extra `ui`) on 127.0.0.1 with usage statistics off. It
shows summary, staging, movement and exceptions, finds single loans, and records sign-off through
the same function and rules as `ecl signoff`. Nothing else on the screen writes.

## Consequences
There is no login: anyone using the computer can type a reviewer name, as with the command line.
It must not be exposed on a network. It is not in the packaged Windows program, to keep that small.
