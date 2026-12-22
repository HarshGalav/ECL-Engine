# How ecl-engine works: code, inputs and outputs

This guide is for engineers who will read, run or change the code. It explains the layout of
the repository, what happens during a run, which files go in and which come out.
For the finance behind the numbers (what ECL, PD, LGD and stages mean) read
[ECL_EXPLAINED.md](ECL_EXPLAINED.md) first or alongside. For step-by-step use by a
non-developer, see the main [README](../README.md).

---

## 1. The big picture

The engine reads a lender's loan data, works out how much money the lender should expect to
lose on those loans, and writes that number with every working behind it.

```
 loan_tape + recoveries + macro files        client.yaml + regulatory/*.yaml
                 │                                        │
                 ▼                                        ▼
        ┌──────────────────────── ecl run ────────────────────────┐
        │ intake → checks → segments → default flag → stages      │
        │ → PD curves (roll rates + macro) → LGD → EAD → ECL      │
        │ → regulatory layer (IRACP, floors, overlays)            │
        └─────────────────────────────────────────────────────────┘
                 │
                 ▼
   runs/<run_id>/  inputs/  config/  outputs/  manifest.json
                 │
     ┌───────────┼──────────────┬──────────────┬──────────────┐
     ▼           ▼              ▼              ▼              ▼
 ecl report  ecl verify     ecl explain   ecl challenger  ecl review
 (Excel,     (re-run and    (movement     (benchmark      (browser screen,
  Word, PDF)  compare        waterfall)    models, never   sign-off)
              hashes)                      booked)
```

Three design rules shape everything:

1. **One pure function does the maths.** `ecl.engine.run_engine(cfg, inputs, floors, iracp)`
   reads nothing from disk and writes nothing. The same function serves the quarterly run,
   `ecl verify` (re-run from archived inputs) and the counterfactual re-runs behind the
   movement waterfall.
2. **A run folder is self-contained.** Everything needed to repeat or audit a run is copied
   into `runs/<run_id>/`. Reports are built only from that folder, never from the original
   inputs.
3. **Same inputs + same config + same code = the same bytes.** Every output file is hashed
   into `manifest.json`, so `ecl verify` can compare hashes directly
   ([ADR 0006](decisions/0006-byte-reproducibility.md)).

---

## 2. Repository layout

```
configs/
  client_template.yaml      every client setting, with comments
  regulatory/               RBI rates and floors, each with `source` and `verified`
data/synthetic/             made-up data from `ecl synth` (git-ignored)
data/clients/               real client data: never committed (git-ignored, blocked by hook)
docs/
  assumptions.md            modelling assumptions register (read by the methodology doc)
  decisions/                ADRs 0001–0024: why each non-obvious choice was made
packaging/                  PyInstaller spec and smoke test for the Windows/macOS program
runs/                       run folders (git-ignored)
src/ecl/                    the engine (below)
tests/
  unit/                     one file per module
  property/                 hypothesis tests (e.g. "ECL is never negative")
  golden/                   20 hand-built loans; expected ECL comes from Excel formulas
  regression/               end-to-end runs, report pack, performance (slow)
```

### 2.1 The `src/ecl` package

Modules are listed in the order a run uses them.

| Package / module | What it does |
| --- | --- |
| `cli.py` | Typer commands (`ecl run`, `ecl report`, …). Thin: parses options, calls the modules below, prints results. |
| `config/models.py`, `loader.py` | Pydantic models for `client.yaml`. Unknown keys, bad values and overlapping segments are rejected with a message saying what to fix. |
| `config/regulatory.py` | Loads `configs/regulatory/*.yaml` (IRACP rates, bank floors, backstop LGD). Every table has `source` and `verified`. |
| `intake/readers.py` | Reads CSV, XLSX or Parquet; applies column mapping; drops PII; casts to the input contract. |
| `intake/schema.py` | The input contracts: column name → type, required or optional, default. |
| `intake/pii.py` | Drops columns whose names look like names, phones, emails, addresses, PAN or Aadhaar, and logs which ones. |
| `intake/mapping.py` | `ecl map-suggest`: guesses which client column matches which engine column; a named person approves the file. |
| `validate/checks.py` | Data-quality checks (DQ001…) and reconciliations; blocking errors stop the run unless signed off in an exceptions file. |
| `segment/filters.py`, `assign.py` | Segment rules such as `product == "vehicle" and secured_flag` are parsed by a restricted parser (no `eval`). Every loan gets exactly one segment; thin segments merge into a parent. |
| `staging/default.py` | Default flag and DPD bucket for every loan-month. |
| `staging/stage.py` | Stage 1, 2 or 3 per loan, including cure probation and the lifetime-PD test. Also the stage transfer matrix. |
| `pd/roll_rate.py` | Monthly transition matrices between DPD buckets, per segment. |
| `pd/term_structure.py` | Turns a matrix into cumulative and marginal PD curves over the loan's life. |
| `macro/regression.py` | Fits default rates against economic drivers (logit GLM, or the Vasicek option). |
| `macro/adjust.py` | Applies each scenario to the PD curves, reverts to the long-run curve, applies the PD floor. |
| `lgd/workout.py` | Loss rate from actual recoveries on past defaults. |
| `lgd/collateral.py` | Loss rate from collateral value after haircut, decline and recovery costs. |
| `ead/amortisation.py` | Expected balance in each future month: amortisation schedule, accrued interest, credit lines × CCF, prepayment survival. |
| `compute/ecl.py` | The ECL sum itself, vectorised over loans × months × scenarios with NumPy. |
| `compute/regulatory.py` | IRACP provision, impairment reserve, RBI bank floors, overlays. |
| `engine.py` | Wires the steps above into `run_engine`. No I/O. |
| `outputs.py` | Writes results to `outputs/` with fixed ordering and float precision. |
| `run.py` | `ecl run`: creates the run folder, archives inputs and config, calls the engine, writes the manifest. |
| `audit/hashing.py`, `manifest.py` | SHA-256 of files and canonical JSON; the manifest model; git commit and dirty flag. |
| `audit/verify.py` | `ecl verify` and `ecl signoff`. |
| `audit/purge.py` | `ecl purge`: deletes a client's inputs and runs, writes a deletion certificate. |
| `explain/waterfall.py` | Movement from last quarter's ECL to this quarter's, step by step. |
| `explain/sensitivity.py` | ECL with PD ±10%, LGD ±10%, each scenario at 100%, and other Stage 2 thresholds. |
| `validate/model_validation.py` | AUC/Gini, calibration, Jeffreys test, PSI. |
| `validate/backtest.py` | Re-runs the model as of a year ago and compares with what actually happened. |
| `report/*` | The report pack: two workbooks, two Word documents, two PDFs. `money.py` is the only place numbers are rounded. |
| `challenger/*` | Benchmark models (vintage, scorecard, gradient boosting + SHAP, CCF). Never used for the booked number. |
| `ui/app.py` | Streamlit review screen. |
| `llm/*` | Optional, off by default: drafts board-note wording. It can never set a number. |
| `synthetic/*` | Generator for made-up loan tapes used in tests and demos. |
| `dates.py`, `errors.py`, `logging.py` | Month arithmetic, exceptions with actionable messages, structured logging. |

A test enforces that `ecl.challenger`, `ecl.llm` and `ecl.ui` are never imported by the
code that produces the booked number.

---

## 3. What happens during `ecl run`

`run.execute_run` (file handling) calls `engine.run_engine` (maths). Step by step:

1. **Load config.** `client.yaml` is validated. Referenced regulatory files are loaded and
   the list of unverified tables is recorded for the "UNVERIFIED REGULATORY INPUTS" banner.
2. **Read inputs.** Each of the four files is read, column-mapped, stripped of PII columns
   and cast to its contract. Missing required columns or failed casts raise a
   `DataContractError` that lists every problem at once.
3. **Data-quality checks.** For example: negative balances, maturity before sanction,
   duplicate loan-months, scenario weights not summing to 1. Errors block the run unless an
   accepted-exceptions file signs them off; warnings are logged into `exceptions.csv`.
4. **Prepare the tape.** Keep snapshots up to the reporting date; add the default flag and
   DPD bucket to every loan-month.
5. **Segment.** Each loan is assigned by its latest snapshot. Segments with too few defaults
   to estimate on their own borrow the parent segment's PD (the merge is logged).
6. **Roll-rate PD.** Count how loans moved between DPD buckets month to month over the last
   `history_months`, per segment → transition matrices → PD curves for up to 360 months.
7. **Macro adjustment.** Fit historical quarterly default rates against the drivers. Each
   scenario's driver path gives a multiplier for the forecast horizon, which then fades back
   to the long-run curve. Floor the 12-month PD at `regulatory.pd_floor`.
8. **Stage.** Every loan is put in Stage 1, 2 or 3 at the reporting date, and also three
   months earlier (for the transfer table).
9. **LGD.** Workout LGD per segment from completed recoveries; collateral LGD per loan where
   configured; regulatory backstop where there are too few defaults.
10. **EAD.** Expected balance for each future month, from the amortisation schedule or the
    credit limit, reduced by the chance the loan is prepaid first.
11. **ECL.** For every loan, scenario and month: PD × LGD × EAD × discount factor, summed
    over 12 months (Stage 1) or the remaining life (Stage 2, POCI), or balance × LGD now
    (Stage 3). Scenarios are weighted. The result is converted to integer paise.
12. **Regulatory layer.** IRACP provision for comparison and impairment reserve; RBI bank
    floors (bank framework only); overlays as separate labelled lines.
13. **Write.** Outputs, validation tables, sensitivity, optional waterfall, then the manifest
    with hashes of everything.

A run on 1 million loan-month rows takes seconds on a laptop (measured on macOS; the hard
limit is 5 minutes on a 16 GB Windows laptop, not yet measured on Windows).

### Money and rounding

- Inside the maths: `float64` NumPy arrays.
- At the edge of the engine: per-loan ECL becomes **integer paise** (1 rupee = 100 paise).
  Totals are sums of integers, so they add up exactly.
- Rupees with two decimals appear only in reports, via `report/money.py`.
- Totals split across rows use largest-remainder allocation so the rows add up to the total.

---

## 4. Inputs

Put four files in one folder (CSV, XLSX or Parquet; the name without extension matters).
`ecl synth --out data/synthetic/` writes examples in the right format.

### 4.1 `loan_tape`: one row per loan per month-end

Ideally 36 months of history. Required columns are in bold.

| Column | Type | Meaning |
| --- | --- | --- |
| **snapshot_date** | date | Month-end the row describes |
| **loan_id** | text | Unique loan identifier |
| **borrower_id** | text | Pseudonymous borrower id (not a name) |
| **product** | text | e.g. `vehicle`, `personal`, `gold` |
| **secured_flag** | bool | Backed by collateral? |
| collateral_type | text | default `none` |
| **sanction_date**, **maturity_date** | date | Start and contractual end |
| **sanctioned_amount** | number | Amount originally approved, ₹ |
| limit | number | Credit limit for revolving lines |
| **outstanding_principal** | number | Principal still owed, ₹ |
| accrued_interest | number | Interest earned but unpaid, ₹ (default 0) |
| **interest_rate** | number | Contract rate, annual, as a fraction (0.12 = 12%) |
| eir, credit_adjusted_eir | number | Effective interest rate (derived from the contract rate if missing) |
| emi | number | Monthly instalment (derived if missing) |
| repayment_frequency | text | default `monthly` |
| **dpd** | integer | Days past due |
| **asset_classification** | text | RBI class: `Standard`, `SMA-0`, `SMA-1`, `SMA-2`, `Substandard`, `Doubtful-1`, `Doubtful-2`, `Doubtful-3`, `Loss` (the NPA list is configurable) |
| restructured_flag, restructure_date | bool, date | Loan terms changed because the borrower struggled |
| poci_flag | bool | Bought or originated already credit-impaired |
| write_off_flag, write_off_amount | bool, number | Written off in the books |
| collateral_value, collateral_valuation_date | number, date | Latest collateral valuation |
| bureau_score_origination, bureau_score_current | integer | Credit bureau score (used by the benchmark models only) |
| watchlist_flag | bool | On the lender's watchlist (a Stage 2 trigger) |
| state, branch | text | Optional, for segmentation |

Extra columns are kept at the end and ignored unless a segment rule uses them.

### 4.2 `recoveries`: cash collected after default

| Column | Type | Meaning |
| --- | --- | --- |
| **loan_id** | text | The defaulted loan |
| **default_date** | date | When it defaulted |
| **cashflow_date** | date | When money came in |
| **amount** | number | Rupees recovered |
| **source** | text | e.g. `collateral`, `borrower`, `settlement` |
| collection_cost | number | Cost of recovering it (default 0) |

### 4.3 `macro_history` and `macro_scenarios`

```
macro_history.csv                    macro_scenarios.csv
quarter,real_gdp_growth,cpi_...      scenario,quarter,real_gdp_growth,...,weight
2024Q1,8.03,4.55,6.00                base,2027Q1,6.10,...,0.60
2024Q2,8.10,4.34,6.00                base,2027Q2,6.22,...,0.60
```

The driver columns must match `macro.drivers` in `client.yaml`. Weights per scenario are the
same on every row and must sum to 1 across scenarios.

### 4.4 `client.yaml`

One file per client; `configs/client_template.yaml` documents every key. The main sections:

| Section | Controls |
| --- | --- |
| `client` | name, framework (`ind_as_nbfc`, `rbi_bank`, `ifrs9`), NBFC layer, reporting date |
| `column_mapping` / `mapping_file` | client column names → engine names |
| `pii` | columns to keep even though their names look personal |
| `segmentation` | segment rules, fallback segment, minimum defaults per segment |
| `default_definition` | DPD threshold (90) and comparison (`gt` = more than 90), restructured and written-off rules |
| `staging` | Stage 2 DPD threshold, SICR thresholds, cure probation months |
| `pd` | method (`roll_rate`), DPD buckets, history length, horizon |
| `lgd` | method per segment, collateral haircuts and costs, workout window, LGD floor, backstop |
| `ead` | prepayment rates, CCF per product, include accrued interest |
| `macro` | drivers, model, expected signs, forecast and reversion horizons |
| `overlays` | management adjustments: amount, reason, approver |
| `regulatory` | IRACP file, bank floors file, PD floor |
| `reconciliation` | trial-balance totals to reconcile against |

---

## 5. Outputs: the run folder

```
runs/<run_id>/
  manifest.json            hashes of every input, config and output file; code version; who signed off
  inputs/                  inputs without PII (for ecl verify)
  config/                  client.yaml (resolved), regulatory/, accepted exceptions, assumptions, ADR index
  prior/                   the parts of the prior run the waterfall needs (if --prior-run)
  outputs/
    loans.parquet          one row per loan: stage, triggers, PD, LGD, EAD, ECL per scenario, final ECL
    summary_by_stage.csv   exposure, ECL and coverage by stage
    summary_by_segment_stage.csv
    stage_transfers.csv    how many loans moved between stages since last quarter
    transition_matrices.csv
    pd_curves.csv          cumulative PD by segment, bucket, scenario and month
    lgd_segments.csv       LGD per segment and the method used
    workout_lgd_loans.csv  per-default recovery workings
    macro_fit_data.csv     data and fitted values of the macro model
    overlays.csv, iracp_comparison.csv, regulatory_floors.csv
    exceptions.csv         every data-quality finding
    sensitivity.csv        ECL under the sensitivity cases
    waterfall.csv          opening → closing ECL in steps (if --prior-run)
    parameters.json        every estimated parameter
    model_state/           full PD curves, macro multipliers, stages (used by later runs)
    validation/            calibration, staging quality, PSI, 12-month backtest, summary.json
  explain/                 waterfall added later by `ecl explain`
  report/                  from `ecl report`:
    ecl_workings.xlsx      sheets: Summary, Loans, Staging, PD curves, Roll rates, LGD, EAD,
                           Scenarios, Floors and IRACP, Overlays, Movement, Validation,
                           Regulatory inputs, Parameters, and Trace (Excel recomputes one loan)
    disclosures.xlsx       tables for the notes to the accounts
    board_note.docx        two-page summary for the board
    methodology.docx       how the numbers were made, assumptions, ADR index
    ecl_summary.pdf, manifest.pdf
  challenger/              from `ecl challenger`: benchmark model comparison (not booked)
```

Example console output of a run on synthetic data:

```
Run written to runs/7315c3cb-…
Loans: 3,780
  Model ecl              INR      36,895,825.53
  Floor topup            INR               0.00
  Overlays               INR       2,500,000.00
  Final ecl              INR      39,395,825.53
  Iracp                  INR      19,770,866.52
  Impairment reserve     INR               0.00
```

---

## 6. Commands

| Command | Does |
| --- | --- |
| `ecl init --folder X` | Writes a starter `client.yaml` and regulatory files |
| `ecl synth --loans N --months M --seed S --out DIR` | Writes a synthetic data set |
| `ecl check-config --config F` | Validates a config without running |
| `ecl validate --config F --inputs DIR` | Runs intake and data-quality checks only |
| `ecl map-suggest --sample F --out mapping.yaml` | Suggests a column mapping for approval |
| `ecl run --config F --inputs DIR [--prior-run ID] [--report]` | One quarterly calculation |
| `ecl report --run ID` | Builds the report pack |
| `ecl explain --run ID` | Adds the movement waterfall later |
| `ecl verify --run ID` | Re-runs from archived inputs and compares every hash |
| `ecl signoff --run ID --reviewer NAME` | Records sign-off in the manifest |
| `ecl challenger --run ID` | Benchmark models, written to `challenger/` only |
| `ecl review` | Opens the local review screen (needs the `ui` extra) |
| `ecl draft-commentary --run ID` | Optional LLM draft of board-note wording (off by default) |
| `ecl purge --client NAME` | Lists, then with `--confirm` deletes, a client's data; writes a certificate |

`--allow-dirty` lets a run use uncommitted code; the manifest records that it did.

---

## 7. Reproducibility and audit

- Rows are sorted before every aggregation, because joins don't keep order and float sums
  depend on order. A slow test compares outputs computed with 1 and 8 threads.
- Excel and Word files are re-zipped with fixed timestamps; PDFs use reportlab's invariant
  mode. Run ids and clock times appear only in `manifest.json`, which is not itself hashed.
- All randomness (synthetic data, benchmark models) uses recorded seeds.
- `ecl verify` copies nothing new: it re-reads `inputs/` and `config/` from the run folder,
  re-runs the engine and compares hashes, so a changed input, config or code version shows up.
- Regulatory values sit only in `configs/regulatory/*.yaml`, never in code.

---

## 8. Tests

```
uv sync --all-extras
uv run pytest -m "not slow"     # ~160 tests, about a minute
uv run pytest -m slow           # 1M-row performance, Excel Trace formulas, thread-count check
uv run ruff check . && uv run ruff format --check . && uv run mypy --strict src
```

- **Golden:** `tests/golden/golden_ecl.xlsx` holds 20 edge-case loans with fixed parameters;
  the expected ECL is computed by Excel formulas (evaluated with the `formulas` package), not
  by engine code. The engine must match each loan to ₹1.
- **Property:** hypothesis checks rules that must always hold, such as "exactly one stage per
  loan", "PD curves never decrease", "the waterfall steps add up to the closing ECL".
- **Regression:** end-to-end runs, report pack contents, verify detects tampering,
  benchmark models leave the booked run unchanged.

---

## 9. Changing the code

- Read the relevant ADR in `docs/decisions/` before changing a modelling choice; add a new
  ADR for a new one, and a row in `docs/assumptions.md` for a new assumption.
- Write the test first for any maths change (golden or property).
- Never hard-code a regulatory number; add it to `configs/regulatory/` with `source` and
  `verified: false`.
- Don't import `ecl.challenger`, `ecl.llm` or `ecl.ui` from the booked path.
- Keep units in names: `rate_annual`, `rate_monthly`, `amount_inr`, `_paise`.
