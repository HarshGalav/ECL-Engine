"""Workout LGD from observed recoveries (build prompt §9.6).

For each default with a *complete* workout window (default date at least
``workout_window_months`` before the reporting date):

    LGD_i = clip(1 - Σ_k (R_k - C_k) (1 + EIR_i)^(-τ_k) / EAD_i, 0, 1)

where τ_k is years from the default date to cash flow k (days / 365), R_k the recovery,
C_k its collection cost and EAD_i the exposure (principal + accrued interest) at the
first month-end in default. Only cash flows inside the window count. Defaults whose
workout is still open are excluded (they would bias LGD upwards). Segment LGD is the
default-weighted mean (EBA/GL/2017/16 §150). A loan that returns to performing after
default counts as LGD 0 only if ``cures_as_zero_loss`` is set.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import polars as pl

from ecl.config.models import LgdConfig
from ecl.dates import month_end_from_index, month_index


@dataclass(frozen=True)
class WorkoutResult:
    loan_level: pl.DataFrame  # loan_id, segment, default_date, ead_at_default, pv_recoveries, lgd
    segment_lgd: dict[str, tuple[float, int]]  # segment -> (lgd, number of defaults)


def eir_expr() -> pl.Expr:
    """EIR (effective annual); derived from the contract rate when missing (ADR 0004)."""
    derived = (1.0 + pl.col("interest_rate") / 12.0).pow(12) - 1.0
    return pl.coalesce(pl.col("eir"), derived)


def default_events(tape: pl.DataFrame) -> pl.DataFrame:
    """First month-end in default for loans observed performing the month-end before.

    ``cured`` is true if the loan is seen performing at any later month-end.
    """
    s = tape.sort("loan_id", "snapshot_date").with_columns(
        prev_default=pl.col("is_default").shift(1).over("loan_id")
    )
    first = (
        s.filter(pl.col("is_default") & pl.col("prev_default").not_())
        .group_by("loan_id")
        .agg(pl.all().sort_by("snapshot_date").first())
    )
    events = first.select(
        "loan_id",
        "segment",
        pl.col("snapshot_date").alias("default_date"),
        (pl.col("outstanding_principal") + pl.col("accrued_interest")).alias("ead_at_default"),
        eir_expr().alias("eir"),
    )
    cured = (
        tape.join(events.select("loan_id", "default_date"), on="loan_id")
        .filter((pl.col("snapshot_date") > pl.col("default_date")) & pl.col("is_default").not_())
        .select("loan_id")
        .unique()
        .with_columns(pl.lit(True).alias("cured"))
    )
    return events.join(cured, on="loan_id", how="left").with_columns(
        pl.col("cured").fill_null(False)
    )


def workout_lgd(
    tape: pl.DataFrame, recoveries: pl.DataFrame, reporting_date: date, cfg: LgdConfig
) -> WorkoutResult:
    events = default_events(tape)
    cutoff = month_end_from_index(month_index(reporting_date) - cfg.workout_window_months)
    complete = events.filter(pl.col("default_date") <= cutoff)
    flows = recoveries.join(complete.select("loan_id", "default_date", "eir"), on="loan_id")
    rate = pl.col("eir") if cfg.discount_rate == "eir" else pl.lit(float(cfg.discount_rate))
    window_end = pl.col("default_date").dt.offset_by(f"{cfg.workout_window_months}mo")
    days = (pl.col("cashflow_date") - pl.col("default_date")).dt.total_days()
    pv = (
        flows.filter(
            (pl.col("cashflow_date") >= pl.col("default_date").dt.month_start())
            & (pl.col("cashflow_date") <= window_end)
        )
        .with_columns(
            (
                (pl.col("amount") - pl.col("collection_cost"))
                * (1.0 + rate).pow(-pl.max_horizontal(days, 0) / 365.0)
            ).alias("pv")
        )
        # Joins do not keep row order and float sums depend on it, so fix the order first.
        .sort("loan_id", "cashflow_date", "pv")
        .group_by("loan_id", maintain_order=True)
        .agg(pl.col("pv").sum().alias("pv_recoveries"))
    )
    loan = complete.join(pv, on="loan_id", how="left").with_columns(
        pl.col("pv_recoveries").fill_null(0.0)
    )
    raw = (1.0 - pl.col("pv_recoveries") / pl.col("ead_at_default")).clip(0.0, 1.0)
    lgd = pl.when(pl.col("ead_at_default") <= 0).then(0.0).otherwise(raw)
    if cfg.cures_as_zero_loss:
        lgd = pl.when(pl.col("cured")).then(0.0).otherwise(lgd)
    loan = loan.with_columns(lgd.alias("lgd")).sort("loan_id")
    seg = (
        loan.group_by("segment")
        .agg(pl.col("lgd").mean().alias("lgd"), pl.len().alias("n"))
        .sort("segment")
    )
    return WorkoutResult(loan, {r[0]: (float(r[1]), int(r[2])) for r in seg.iter_rows()})
