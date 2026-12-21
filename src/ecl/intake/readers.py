"""Read input files (CSV, XLSX, Parquet), apply column mapping, drop PII, conform types."""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path

import polars as pl

from ecl.config.models import ClientConfig
from ecl.errors import DataContractError
from ecl.intake.pii import PiiDecision, pii_decisions
from ecl.intake.schema import LOAN_TAPE, MACRO_HISTORY, MACRO_SCENARIOS, RECOVERIES, conform
from ecl.logging import get_logger

log = get_logger(__name__)
SUFFIXES = (".parquet", ".csv", ".xlsx")


def read_table(path: Path) -> pl.DataFrame:
    """Read one file by extension. Text columns stay text; typing happens in ``conform``."""
    suffix = path.suffix.lower()
    if suffix == ".parquet":
        return pl.read_parquet(path)
    if suffix == ".csv":
        return pl.read_csv(path, infer_schema_length=0)  # all text; cast explicitly later
    if suffix == ".xlsx":
        return pl.read_excel(path, infer_schema_length=0)
    raise DataContractError(f"Unsupported file type {suffix!r} for {path}; use {SUFFIXES}")


def find_input(inputs_dir: Path, stem: str) -> Path:
    """Locate ``<stem>.parquet|.csv|.xlsx`` (or an exact file name) in ``inputs_dir``."""
    exact = inputs_dir / stem
    if exact.suffix and exact.is_file():
        return exact
    for s in SUFFIXES:
        cand = inputs_dir / f"{Path(stem).stem}{s}"
        if cand.is_file():
            return cand
    raise DataContractError(
        f"Input '{stem}' not found in {inputs_dir} (looked for {', '.join(SUFFIXES)})"
    )


@dataclass(frozen=True)
class Inputs:
    loan_tape: pl.DataFrame
    recoveries: pl.DataFrame
    macro_history: pl.DataFrame
    macro_scenarios: pl.DataFrame
    files: dict[str, Path]
    pii_dropped: list[PiiDecision] = field(default_factory=list)


def _map_and_strip(
    df: pl.DataFrame, cfg: ClientConfig, name: str
) -> tuple[pl.DataFrame, list[PiiDecision]]:
    mapping = {k: v for k, v in cfg.column_mapping.items() if k in df.columns}
    df = df.rename(mapping)
    decisions = pii_decisions(df.columns, cfg.pii.allow_columns)
    dropped = [d for d in decisions if d.dropped]
    for d in dropped:
        log.warning("intake.pii_column_dropped", file=name, column=d.column, reason=d.reason)
    return df.drop([d.column for d in dropped]), dropped


def load_inputs(inputs_dir: Path, cfg: ClientConfig) -> Inputs:
    files = {
        "loan_tape": find_input(inputs_dir, "loan_tape"),
        "recoveries": find_input(inputs_dir, "recoveries"),
        "macro_history": find_input(inputs_dir, "macro_history"),
        "macro_scenarios": find_input(inputs_dir, cfg.macro.scenarios_file),
    }
    tape_raw, dropped = _map_and_strip(read_table(files["loan_tape"]), cfg, "loan_tape")
    rec_raw, dropped_r = _map_and_strip(read_table(files["recoveries"]), cfg, "recoveries")
    tape = conform(tape_raw, LOAN_TAPE, "loan_tape").sort(["loan_id", "snapshot_date"])
    rec = conform(rec_raw, RECOVERIES, "recoveries").sort(["loan_id", "cashflow_date", "source"])
    hist = _numeric_macro(
        conform(read_table(files["macro_history"]), MACRO_HISTORY, "macro_history")
    )
    scen = _numeric_macro(
        conform(read_table(files["macro_scenarios"]), MACRO_SCENARIOS, "macro_scenarios")
    )
    missing = [d for d in cfg.macro.drivers if d not in hist.columns or d not in scen.columns]
    if missing and cfg.macro.model == "logit_regression":
        raise DataContractError(f"macro driver column(s) {missing} missing from macro files")
    log.info(
        "intake.loaded",
        loan_tape_rows=tape.height,
        recoveries_rows=rec.height,
        macro_quarters=hist.height,
        scenarios=scen["scenario"].n_unique(),
    )
    return Inputs(
        tape,
        rec,
        hist.sort("quarter"),
        scen.sort(["scenario", "quarter"]),
        files,
        dropped + dropped_r,
    )


def _numeric_macro(df: pl.DataFrame) -> pl.DataFrame:
    keep_text = {"quarter", "scenario"}
    return df.with_columns(
        pl.col(c).cast(pl.Float64, strict=True) for c in df.columns if c not in keep_text
    )


def archive_input(path: Path, cfg: ClientConfig, dest_dir: Path) -> Path:
    """Copy an input file into the run archive without personal data.

    A CSV or Parquet file with no PII-looking column is copied byte for byte. Otherwise
    (and always for XLSX, whose other sheets are never inspected) the parsed table minus the
    PII columns is written as ``<stem>.parquet``; the run is reproducible from it because
    the engine never reads the dropped columns.
    """
    raw = read_table(path)
    mapped = {c: cfg.column_mapping.get(c, c) for c in raw.columns}
    flagged = {
        d.column for d in pii_decisions(list(mapped.values()), cfg.pii.allow_columns) if d.dropped
    }
    drop = [c for c, m in mapped.items() if m in flagged]
    if not drop and path.suffix.lower() != ".xlsx":
        return Path(shutil.copy2(path, dest_dir / path.name))
    dest = dest_dir / f"{path.stem}.parquet"
    raw.drop(drop).write_parquet(dest, compression="zstd", statistics=False)
    return dest
