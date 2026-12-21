# 0016 — Report pack is built only from the run folder and is byte-reproducible

- Status: accepted
- Date: 2026-12-22

## Context
A reviewer must be able to trace any loan from the Excel file alone, and reports must never
show a number that differs from the run's outputs.

## Decision
- `ecl report` reads `runs/<id>/` and never recomputes ECL. Rounding happens only in
  `ecl.report.money` and in Excel cell formats.
- `ecl_workings.xlsx` has a **Trace** sheet: type a loan id and formulas recompute its ECL
  from the Loans, PD curves and Parameters sheets. A slow test evaluates those formulas with
  the `formulas` package, not the engine, for every stage and LGD method.
- Word and PDF text comes from Jinja2 templates with strict undefined variables. Client text
  cannot add markup, and text starting with `=` is written to Excel as text, never a formula.
- XLSX and DOCX files are re-zipped with fixed timestamps; PDFs use reportlab's `invariant`.
- `manifest.json` and `manifest.pdf` in the pack change at sign-off, so they are not hashed.

## Consequences
The workbook holds one row per loan, so Excel's 1,048,576-row limit applies; the writer stops
with a clear message above it. Formula cells have no cached value until Excel calculates them
(Protected View shows them empty until "Enable Editing").
