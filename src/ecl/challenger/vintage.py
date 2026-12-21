"""Vintage view: default hazard by months on book (MOB).

For each segment, over loan-months that were performing at the previous month-end:

    hazard(m) = defaults during month m on book / loans at risk in month m
    cumulative_pd(m) = 1 − Π_{u<=m} (1 − hazard(u))

At-risk counting (Kaplan-Meier) copes with loans that enter the tape part-way through their
life and with loans that close. Beyond the last month with ``min_at_risk`` loans the curve is
not extended, because there is no evidence for it.
"""

from __future__ import annotations

import polars as pl

from ecl.dates import quarter_label

MIN_AT_RISK = 50


def _mi(c: str) -> pl.Expr:
    return pl.col(c).dt.year().cast(pl.Int32) * 12 + pl.col(c).dt.month().cast(pl.Int32)


def _at_risk(tape: pl.DataFrame) -> pl.DataFrame:
    """One row per loan-month that followed a performing month-end exactly one month earlier."""
    t = tape.sort("loan_id", "snapshot_date").with_columns(
        _mi("snapshot_date").alias("mi"), (_mi("snapshot_date") - _mi("sanction_date")).alias("mob")
    )
    return t.with_columns(
        pl.col("is_default").shift(1).over("loan_id").alias("prev"),
        pl.col("mi").shift(1).over("loan_id").alias("prev_mi"),
    ).filter(pl.col("prev").not_() & (pl.col("mi") - pl.col("prev_mi") == 1) & (pl.col("mob") >= 1))


def _curve(g: pl.DataFrame, by: list[str], min_at_risk: int) -> pl.DataFrame:
    c = (
        g.group_by([*by, "mob"])
        .agg(pl.len().alias("at_risk"), pl.col("is_default").sum().alias("defaults"))
        .sort([*by, "mob"])
        .with_columns(
            ((pl.col("at_risk") < min_at_risk).cum_sum().over(by) == 0).alias("supported")
        )
        .filter(pl.col("supported"))
        .drop("supported")
        .with_columns((pl.col("defaults") / pl.col("at_risk")).alias("hazard"))
    )
    return c.with_columns(
        (1.0 - (1.0 - pl.col("hazard")).cum_prod().over(by)).alias("cumulative_pd")
    )


def vintage_curves(tape: pl.DataFrame, min_at_risk: int = MIN_AT_RISK) -> pl.DataFrame:
    """segment, mob, at_risk, defaults, hazard, cumulative_pd."""
    return _curve(_at_risk(tape), ["segment"], min_at_risk)


def cohort_curves(tape: pl.DataFrame, min_at_risk: int = MIN_AT_RISK) -> pl.DataFrame:
    """The same by origination quarter, for cohorts seen from their first month on book."""
    r = _at_risk(tape).with_columns(
        pl.col("sanction_date").map_elements(quarter_label, return_dtype=pl.String).alias("cohort")
    )
    whole = (
        r.group_by("segment", "cohort").agg(pl.col("mob").min().alias("m")).filter(pl.col("m") == 1)
    )
    r = r.join(whole.select("segment", "cohort"), on=["segment", "cohort"], how="semi")
    return _curve(r, ["segment", "cohort"], min_at_risk)
