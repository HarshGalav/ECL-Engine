# 0005 — Segment filters parsed by a restricted AST

- Status: accepted
- Date: 2026-12-21

## Context
Segment filters are strings like `product == 'vehicle' and secured_flag`. Evaluating them
with `eval` or `DataFrame.query` would let a config file run arbitrary code.

## Options considered
1. Python `eval` — rejected (code execution).
2. Polars SQL expressions — safe, but changes the syntax the prompt showed and allows more
   than segmentation needs.
3. Parse with `ast.parse(mode="eval")` and allow only: column names, string/number/bool
   literals, comparisons (`== != < <= > >=`, `in`, `not in` with literal lists), `and`,
   `or`, `not`. Translate to Polars expressions. **Chosen.**

## Decision
Option 3. Unknown columns and any other syntax fail at config validation with the filter
text and position. Every loan must match exactly one segment: overlaps are errors;
unmatched loans go to `fallback_segment` or are an error if none is configured.

## References
OWASP guidance on code injection; SR 11-7 (controls over model inputs).
