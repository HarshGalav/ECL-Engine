# ecl-engine

Calculates Expected Credit Loss (ECL) for Indian lenders under Ind AS 109, the RBI ECL
directions for banks, and IFRS 9. It runs on your own computer and writes an Excel file with
all workings, a board note, disclosure tables, a methodology document and an audit manifest.

> **Before you report any number:** the RBI rates and floors in `regulatory/` are placeholders
> that nobody has checked against the RBI text yet. Every report says so in red until someone
> verifies them (step 7).

> **Further reading:** [docs/HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md) explains the code, inputs and
> outputs; [docs/ECL_EXPLAINED.md](docs/ECL_EXPLAINED.md) explains the finance behind the numbers
> for readers without a banking background.

## Run a quarter on Windows

You need the `ecl` program folder and your loan data. You do not need Python.

**1. Open the program.** Unzip the `ecl` folder, for example to `C:\ecl`. Open the Start menu,
type `cmd`, press Enter, and type:

```
cd C:\ecl
ecl --help
```

**2. Try it on made-up data.** This checks that everything works before you use real loans.

```
ecl init --folder example
ecl synth --out example\inputs --loans 8000
ecl run --config example\client.yaml --inputs example\inputs --report
```

The last lines show the folder of the finished run, `runs\<run id>`. Open
`report\ecl_workings.xlsx` inside it.

**3. Create settings for your company.** Run `ecl init --folder mycompany`, then open
`mycompany\client.yaml` in Notepad. At least set `client: name`, `framework`, `nbfc_layer` and
`reporting_date`, and replace the example overlay (use `overlays: []` for none). Each setting
has a comment. To check the file:

```
ecl check-config --config mycompany\client.yaml
```

**4. Put your data in one folder**, for example `data\clients\mycompany\2026Q4`:

| File (CSV, XLSX or Parquet) | Contents |
| --- | --- |
| `loan_tape` | One row per loan per month-end, ideally for the last 36 months |
| `recoveries` | Cash recovered after default: `loan_id`, `default_date`, `cashflow_date`, `amount`, `source` |
| `macro_history` | `quarter` (like `2026Q4`) and one column per economic driver |
| `macro_scenarios` | `scenario`, `quarter`, `weight` and the same drivers for future quarters |

The files from step 2 show the exact format. Leave out names, phone numbers, PAN and similar
data. The program drops columns that look like personal data, but it judges by column name only.

**5. Match your column names.** Skip this if your columns already have the names used in step 2.

```
ecl map-suggest --sample data\clients\mycompany\2026Q4\loan_tape.csv --out mycompany\mapping.yaml
```

Open `mycompany\mapping.yaml`, check every line, and fill in `approved: true`, `approved_by` and
`approved_on`. Then set `mapping_file: "mapping.yaml"` in `client.yaml`.

**6. Check the data, then run.** `--prior-run` adds the movement since last quarter; leave it out
the first time.

```
ecl validate --config mycompany\client.yaml --inputs data\clients\mycompany\2026Q4
ecl run --config mycompany\client.yaml --inputs data\clients\mycompany\2026Q4 --prior-run <last run id> --report
```

**7. Review and sign off.** To check one loan by hand, open the **Trace** sheet in
`ecl_workings.xlsx`, click *Enable Editing*, and type a loan ID in the yellow cell. Someone who
checks a regulatory value against the RBI text sets `verified: true` next to it in
`mycompany\regulatory\`. When the review is done:

```
ecl verify --run <run id>
ecl signoff --run <run id> --reviewer "Full Name"
```

`verify` repeats the calculation from the saved copy and confirms that nothing has changed.
After sign-off, the run can no longer be edited with this program.

## If something goes wrong

| Message | What to do |
| --- | --- |
| `unknown key (check spelling)` | A setting in `client.yaml` is misspelt or indented wrongly |
| Missing required fields | Your file lacks a column: do step 5, or add the column |
| Blocking data errors (`DQ...`) | Fix the data. If the data is right, a named person can accept the error (below) |
| `mapping ... has not been approved` | Finish step 5 |
| Every macro driver had the wrong sign | Too little history for the regression: set `macro: model` to `vasicek_z` or `none` |

To accept a blocking error, write a file such as `accepted.yaml` and add
`--accept-exceptions accepted.yaml` to `ecl run`. The reason appears in the audit trail.

```yaml
accepted:
  - check_id: "DQ010"
    reason: "DPD jumps come from the June system migration, checked by operations"
    signed_off_by: "Full Name"
    signed_off_on: "2026-12-31"
```

## Delete a client's data

`ecl purge --client "Client Name" --inputs data\clients\mycompany` lists what would be deleted.
Add `--confirm "Client Name"` to delete it and get a certificate. Signed-off runs are kept unless
you add `--include-signed-off`; check your record-retention rules first.

## For developers

```
uv sync --all-extras                            # or plain `uv sync` for the core engine only
uv run pytest -m "not slow"                     # fast tests
uv run pytest -m slow                           # 1M-row performance and Excel formula checks
uv run ruff check . && uv run ruff format --check . && uv run mypy --strict src
uv run --group build pyinstaller packaging/ecl.spec --noconfirm   # packaged program in dist/ecl
packaging/smoke_test.sh dist/ecl
```

Build releases from a clean commit; a build with uncommitted code refuses to run without
`--allow-dirty`. PyInstaller cannot cross-compile, so the CI job `windows-package` builds the
Windows version. Design decisions are in [docs/decisions](docs/decisions/README.md) and modelling
assumptions in [docs/assumptions.md](docs/assumptions.md).

Two extra commands need the Python install, not the packaged program. `ecl review` opens a review
screen in the browser, on this computer only. `ecl challenger --run <run id>` compares scorecard
and gradient-boosting PDs with the booked method. It never changes the booked ECL.

The optional language-model features (`llm:` in the config) are off by default. They can suggest
column mappings and draft commentary, and cannot change a number. With `anthropic` or `openai`,
portfolio totals and masked samples leave your computer; with `ollama` they do not.
