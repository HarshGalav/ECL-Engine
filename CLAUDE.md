# ecl-engine — working notes for coding agents

Audit-grade Expected Credit Loss engine (Ind AS 109 for NBFCs/HFCs/ARCs; RBI bank ECL
directions from 1 April 2027; IFRS 9). Glass-box models, reproducible to the rupee,
config-driven, with an auto-generated report pack and audit manifest.

## Hard constraints (never relax without the product owner's approval)
1. Every number comes from tested Python; an LLM never sets, changes or rounds a number.
2. Same inputs + config + code = byte-identical outputs; every run writes a manifest.
3. One codebase; client differences live in validated YAML (`configs/`).
4. Regulatory numbers live only in `configs/regulatory/*.yaml` with `source` and
   `verified`; never hard-code them. Unknown facts: conservative, configurable,
   `TODO(verify)`.
5. No personal data: intake drops PII-looking columns and logs it.
6. Explainable models only for the booked number; ML is challenger-only.
7. Maths is test-first: golden + property tests.
8. float64 inside maths; `Decimal` at the report boundary; round only at presentation.
9. 1M loan-month rows in < 5 min on a 16 GB laptop; no mandatory cloud.

## Decision tiers
- Tier 1 (decide): structure, naming, libraries within a category, tests, layout.
- Tier 2 (decide + ADR in `docs/decisions/`): spec deviations, modelling choices, new deps.
- Tier 3 (stop and ask): meaning of a reported number, regulatory values, privacy/legal,
  network use, deleting data, scope > ~1 day.

## Commands
```
uv sync --all-extras         # install (core engine only: uv sync)
uv run pytest -m "not slow"  # fast tests
uv run ruff check . && uv run ruff format --check . && uv run mypy --strict src
uv run ecl synth --loans 50000 --months 36 --seed 42 --out data/synthetic/
uv run ecl run --config configs/client_template.yaml --inputs data/synthetic/ --report
uv run ecl verify --run <id> # also: report, explain, signoff, challenger, review, purge
uv run pytest -m slow        # 1M-row performance, Excel Trace formulas (about 5 minutes)
```

## Conventions
- Do not pipe quality gates through `tail` in `&&` chains: it hides the exit code.
- `ecl.challenger`, `ecl.llm` and `ecl.ui` must never be imported by the booked path (tested).
- Units in names: `rate_annual`, `rate_monthly`, `amount_inr`.
- Public functions document formula, units and assumption.
- Log with structlog; raise `ecl.errors.*` with actionable messages.
- New modelling assumptions go in `docs/assumptions.md`; Tier 2 decisions get an ADR.
- Never commit client data (`data/clients/`), `.env`, or spreadsheets outside `tests/golden/`.
