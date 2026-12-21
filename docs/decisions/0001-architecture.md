# 0001 — Overall architecture and stack

- Status: accepted
- Date: 2026-12-21
- Tier: 2 (records changes to the build-prompt defaults)

## Context

`ecl-engine` computes Ind AS 109 / RBI / IFRS 9 expected credit loss for Indian lenders and
produces an audit pack. The priorities, in order, are: correctness, auditability and
reproducibility, explainability, simplicity, performance. It must run on a 16 GB laptop
(Windows or Linux), with no cloud services, and process 1M loan-month rows in under five
minutes.

## Options considered

1. **Pipeline of pure functions over Polars frames and NumPy arrays** (chosen). Each stage
   (intake → validate → segment → PD → staging → LGD → EAD → ECL → regulatory layer →
   explain → report) takes typed inputs and returns typed results; no hidden state.
2. A DuckDB/SQL-centric pipeline. Strong for joins on very large tapes but harder to test
   maths in isolation and to keep reproducible across versions.
3. pandas throughout. Familiar, but slower and less strict on types and nulls.

## Decision

- **Language & packaging:** Python 3.12, PEP 621 `pyproject.toml`, `uv` with `uv.lock`
  (lockfile hash goes into every manifest), hatchling build, `src/` layout. The package
  sits at the repository root rather than in a nested `ecl-engine/` folder.
- **Data:** Polars for tabular work, NumPy for vectorised maths (loans × months ×
  scenarios arrays). Parquet for internal outputs. **DuckDB dropped** from the defaults:
  Polars covers the 1M-row target; it can be added later if a client tape needs it.
- **Validation:** Pydantic v2 for config (`extra="forbid"` so YAML typos fail), Pandera
  (Polars backend) for dataframes.
- **Statistics:** SciPy, statsmodels. scikit-learn only in the optional `ml` extra
  (challenger model, Phase 5).
- **Reports:** openpyxl, python-docx, Jinja2, and **reportlab** (new; ADR 0007) for PDFs.
- **CLI:** Typer. **Logging:** structlog JSON.
- **Quality:** pytest + Hypothesis, ruff, mypy `--strict`, pre-commit, GitHub Actions on
  Ubuntu and Windows.
- **Money:** float64 inside the maths; `Decimal` at the report boundary, rounded to paise
  only at presentation. Aggregates that feed reports are summed in `Decimal` after a
  deterministic sort so results do not depend on thread scheduling (ADR 0006).
- **Regulatory numbers** live only in `configs/regulatory/*.yaml`, each with `source`,
  `verified` and `confidence`; unverified values are listed on every report.
- **Run folders:** `runs/<run_id>/` holds archived inputs, resolved config, outputs,
  exception log and `manifest.json`; git-ignored.

### Changes to the build-prompt defaults (summary; each has its own ADR)

| ADR | Change |
| --- | --- |
| 0002 | Default = DPD **> 90** (user decision); comparison operator explicit in config |
| 0003 | Prepayment enters once, as a survival factor; transition matrix conditional on survival |
| 0004 | Monthly discount rate from effective annual EIR; one discounting path per LGD method |
| 0005 | Segment filters parsed by a restricted AST into Polars expressions (no `eval`) |
| 0006 | Byte-for-byte reproducibility measures (sorting, Decimal sums, pinned file metadata) |
| 0007 | reportlab for PDF output |
| 0008 | Golden test workbook with live formulas, evaluated by the `formulas` package |
| 0009 | Regulatory tables filled with best-recall values, flagged unverified (user decision) |

Further ADRs are added as modules are built (macro reversion, PD floor, waterfall order,
origination PD for SICR).

Also fixed: the prompt's example YAML put `min_defaults_per_segment` inside a list, which is
not valid YAML; segmentation is now a mapping with `segments`, `fallback_segment` and
`min_defaults_per_segment`.

## Consequences

- Each module can be unit- and property-tested in isolation; counterfactual re-runs needed
  by the movement waterfall are cheap because `compute` is a pure function.
- Polars API changes are pinned by `uv.lock`; upgrades are deliberate and change the
  lockfile hash recorded in manifests.

## References

- SR 11-7 (model risk management: documentation, reproducibility).
- PEP 621; mypy strict mode.
