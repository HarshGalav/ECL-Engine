"""Data-quality checks and reconciliations (build prompt §9.1).

Each check returns zero or one :class:`DQException`. ``error`` severity stops the run
unless the check id is signed off in an ``--accept-exceptions`` file; ``warning`` and
``info`` are reported and the run continues.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal

import polars as pl
import yaml
from pydantic import BaseModel, ConfigDict, Field

from ecl.config.models import ClientConfig
from ecl.errors import ConfigError, DataQualityError
from ecl.intake.readers import Inputs

Severity = Literal["error", "warning", "info"]
SAMPLE = 5
SMA_BANDS = {"Standard": (0, 0), "SMA-0": (1, 30), "SMA-1": (31, 60), "SMA-2": (61, 90)}


@dataclass(frozen=True)
class DQException:
    check_id: str
    severity: Severity
    description: str
    row_count: int
    sample_ids: tuple[str, ...]


def _exc(check_id: str, sev: Severity, desc: str, bad: pl.DataFrame) -> list[DQException]:
    if bad.height == 0:
        return []
    ids = (
        bad["loan_id"].unique(maintain_order=True).head(SAMPLE).to_list()
        if "loan_id" in bad.columns
        else []
    )
    return [DQException(check_id, sev, desc, bad.height, tuple(str(i) for i in ids))]


def check_duplicates(t: pl.DataFrame) -> list[DQException]:
    bad = t.filter(pl.struct("loan_id", "snapshot_date").is_duplicated())
    return _exc("DQ001", "error", "Duplicate (loan_id, snapshot_date) rows", bad)


def check_gaps(t: pl.DataFrame) -> list[DQException]:
    """Loan missing for one or more calendar month-ends and then reappearing."""
    mi = pl.col("snapshot_date").dt.year().cast(pl.Int32) * 12 + pl.col(
        "snapshot_date"
    ).dt.month().cast(pl.Int32)
    g = t.sort(["loan_id", "snapshot_date"]).with_columns(gap=mi.diff().over("loan_id"))
    return _exc(
        "DQ002",
        "warning",
        "Loan disappears and reappears without closure or write-off",
        g.filter(pl.col("gap") > 1),
    )


def check_dpd_vs_class(t: pl.DataFrame, cfg: ClientConfig) -> list[DQException]:
    out: list[DQException] = []
    npa = cfg.default_definition.npa_classes
    first_default = cfg.default_definition.first_default_dpd
    out += _exc(
        "DQ003",
        "error",
        f"DPD >= {first_default} but classified Standard/SMA",
        t.filter((pl.col("dpd") >= first_default) & ~pl.col("asset_classification").is_in(npa)),
    )
    cond = pl.lit(False)
    for cls, (lo, hi) in SMA_BANDS.items():
        cond = cond | ((pl.col("asset_classification") == cls) & ~pl.col("dpd").is_between(lo, hi))
    out += _exc(
        "DQ004", "warning", "DPD outside the band implied by Standard/SMA class", t.filter(cond)
    )
    known = [*SMA_BANDS, *npa]
    out += _exc(
        "DQ005",
        "error",
        f"Unknown asset_classification (expected one of {known})",
        t.filter(~pl.col("asset_classification").is_in(known)),
    )
    return out


def check_amounts(t: pl.DataFrame) -> list[DQException]:
    out: list[DQException] = []
    out += _exc(
        "DQ006",
        "warning",
        "Term-loan outstanding principal > 101% of sanctioned amount",
        t.filter(
            pl.col("limit").is_null()
            & (pl.col("outstanding_principal") > 1.01 * pl.col("sanctioned_amount"))
        ),
    )
    out += _exc(
        "DQ007",
        "error",
        "maturity_date on or before sanction_date",
        t.filter(pl.col("maturity_date") <= pl.col("sanction_date")),
    )
    neg = pl.lit(False)
    for c in (
        "outstanding_principal",
        "accrued_interest",
        "sanctioned_amount",
        "interest_rate",
        "dpd",
    ):
        neg = neg | (pl.col(c) < 0)
    neg = neg | (pl.col("eir").fill_null(0) < 0)
    out += _exc("DQ008", "error", "Negative balance, rate or DPD", t.filter(neg))
    q = t.group_by("product").agg(
        q1=pl.col("interest_rate").quantile(0.25), q3=pl.col("interest_rate").quantile(0.75)
    )
    j = t.join(q, on="product").with_columns(iqr=pl.col("q3") - pl.col("q1"))
    out += _exc(
        "DQ009",
        "warning",
        "Interest rate outlier (outside Q1-3*IQR .. Q3+3*IQR by product)",
        j.filter(
            (pl.col("interest_rate") < pl.col("q1") - 3 * pl.col("iqr"))
            | (pl.col("interest_rate") > pl.col("q3") + 3 * pl.col("iqr"))
        ),
    )
    return out


def check_dpd_jumps(t: pl.DataFrame) -> list[DQException]:
    s = t.sort(["loan_id", "snapshot_date"]).with_columns(
        prev_dpd=pl.col("dpd").shift(1).over("loan_id"),
        prev_date=pl.col("snapshot_date").shift(1).over("loan_id"),
    )
    elapsed = (pl.col("snapshot_date") - pl.col("prev_date")).dt.total_days()
    bad = s.filter(
        pl.col("prev_dpd").is_not_null() & ((pl.col("dpd") - pl.col("prev_dpd")) > elapsed)
    )
    return _exc(
        "DQ010", "error", "DPD increased by more than the days elapsed since last snapshot", bad
    )


def check_dates(t: pl.DataFrame, reporting_date: date) -> list[DQException]:
    out: list[DQException] = []
    not_me = t.filter(pl.col("snapshot_date") != pl.col("snapshot_date").dt.month_end())
    out += _exc("DQ011", "error", "snapshot_date is not a month-end", not_me)
    if t.filter(pl.col("snapshot_date") == reporting_date).height == 0:
        out.append(
            DQException(
                "DQ012", "error", f"No snapshot at the reporting date {reporting_date}", 0, ()
            )
        )
    out += _exc(
        "DQ013",
        "warning",
        "Snapshots after the reporting date (ignored by the run)",
        t.filter(pl.col("snapshot_date") > reporting_date),
    )
    return out


def check_reporting_snapshot(
    cur: pl.DataFrame, rec: pl.DataFrame, t: pl.DataFrame
) -> list[DQException]:
    out: list[DQException] = []
    out += _exc(
        "DQ014",
        "info",
        "EIR missing; derived from contract rate (ADR 0004)",
        cur.filter(pl.col("eir").is_null()),
    )
    out += _exc(
        "DQ015",
        "warning",
        "Secured loan without collateral value at reporting date",
        cur.filter(pl.col("secured_flag") & pl.col("collateral_value").is_null()),
    )
    known = t.select("loan_id").unique()
    out += _exc(
        "DQ016",
        "warning",
        "Recovery cash flows for loan ids not in the loan tape",
        rec.join(known, on="loan_id", how="anti"),
    )
    out += _exc(
        "DQ017",
        "error",
        "Recovery cash flow dated before its default date",
        rec.filter(pl.col("cashflow_date") < pl.col("default_date")),
    )
    return out


def check_scenarios(scen: pl.DataFrame) -> list[DQException]:
    w = scen.group_by("scenario").agg(
        pl.col("weight").n_unique().alias("nw"), pl.col("weight").first()
    )
    out: list[DQException] = []
    if (w["nw"] > 1).any():
        out.append(
            DQException(
                "DQ018", "error", "A scenario has different weights in different quarters", 0, ()
            )
        )
    total = float(w["weight"].sum())
    if abs(total - 1.0) > 1e-9:
        out.append(DQException("DQ019", "error", f"Scenario weights sum to {total}, not 1", 0, ()))
    return out


def _sum_inr(s: pl.Series) -> Decimal:
    """Exact rupee total: round each value to paise, sum as integers."""
    paise = (s.fill_null(0.0) * 100).round(0).cast(pl.Int64).sum()
    return Decimal(int(paise)) / 100


def check_reconciliation(cur: pl.DataFrame, cfg: ClientConfig) -> list[DQException]:
    rc = cfg.reconciliation
    out: list[DQException] = []
    npa_mask = pl.col("asset_classification").is_in(cfg.default_definition.npa_classes)
    pairs = (
        ("REC001", "trial balance", rc.trial_balance_outstanding_inr, cur),
        ("REC002", "NPA regulatory return", rc.npa_return_total_inr, cur.filter(npa_mask)),
    )
    for check_id, label, expected, rows in pairs:
        if expected is None:
            continue
        total = _sum_inr(rows["outstanding_principal"])
        diff = total - expected
        if abs(diff) > rc.tolerance_inr:
            desc = f"Tape outstanding {total} differs from {label} {expected} by {diff}"
            out.append(DQException(check_id, "error", desc, rows.height, ()))
    return out


def run_checks(inputs: Inputs, cfg: ClientConfig) -> list[DQException]:
    rd = cfg.client.reporting_date
    later = inputs.loan_tape.filter(pl.col("snapshot_date") > rd)
    t = inputs.loan_tape.filter(pl.col("snapshot_date") <= rd)  # what the run uses
    cur = t.filter(pl.col("snapshot_date") == rd)
    checks: list[Callable[[], list[DQException]]] = [
        lambda: check_duplicates(t),
        lambda: check_gaps(t),
        lambda: check_dpd_vs_class(t, cfg),
        lambda: check_amounts(t),
        lambda: check_dpd_jumps(t),
        lambda: check_dates(pl.concat([t, later]), rd),
        lambda: check_reporting_snapshot(cur, inputs.recoveries, t),
        lambda: check_scenarios(inputs.macro_scenarios),
        lambda: check_reconciliation(cur, cfg),
    ]
    return [e for c in checks for e in c()]


class Acceptance(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    check_id: str
    reason: str = Field(min_length=10)
    signed_off_by: str = Field(min_length=1)
    signed_off_on: date


class AcceptanceFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    accepted: list[Acceptance]


def load_acceptances(path: Path) -> AcceptanceFile:
    try:
        return AcceptanceFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"Cannot read accept-exceptions file {path}: {exc}") from exc


def enforce(excs: list[DQException], accepted: AcceptanceFile | None) -> list[DQException]:
    """Raise if any ``error`` is not signed off. Returns the blocking errors that were accepted."""
    ok = {a.check_id for a in accepted.accepted} if accepted else set()
    errors = [e for e in excs if e.severity == "error"]
    blocking = [e for e in errors if e.check_id not in ok]
    if blocking:
        lines = [
            f"  {e.check_id}: {e.description} ({e.row_count} rows; e.g. {', '.join(e.sample_ids)})"
            for e in blocking
        ]
        raise DataQualityError(
            "Blocking data-quality errors found. Fix the data, or document sign-off in a YAML "
            "file passed with --accept-exceptions:\n" + "\n".join(lines)
        )
    return [e for e in errors if e.check_id in ok]


def exceptions_frame(excs: list[DQException]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "check_id": [e.check_id for e in excs],
            "severity": [e.severity for e in excs],
            "description": [e.description for e in excs],
            "row_count": [e.row_count for e in excs],
            "sample_ids": [";".join(e.sample_ids) for e in excs],
        },
        schema={
            "check_id": pl.String,
            "severity": pl.String,
            "description": pl.String,
            "row_count": pl.Int64,
            "sample_ids": pl.String,
        },
    )
