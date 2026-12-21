# 0007 — reportlab for PDF output

- Status: accepted
- Date: 2026-12-21

## Context
`ecl_summary.pdf` and `manifest.pdf` need a PDF writer that works offline on Windows.

## Options considered
1. Convert docx → PDF with LibreOffice/Word: external install, not reproducible.
2. WeasyPrint: needs system Cairo/Pango libraries, awkward on Windows.
3. reportlab: pure Python wheels, deterministic output with `invariant=1`. **Chosen.**

## Decision
Add `reportlab` as a runtime dependency.

## References
reportlab user guide (invariant mode).
