"""Loan-level samples for the scorecard and the challenger: features now, default in 12 months.

Test sample: loans performing at reporting date − 12 months. Development sample: loans
performing at the quarter-ends whose 12-month outcome ends on or before that date, so no
outcome used in development overlaps the test period. A loan can appear at several quarter-ends;
its rows are correlated, so p-values are optimistic.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import polars as pl

from ecl.dates import month_end_from_index, month_index
from ecl.errors import DataQualityError

NUMERIC = (
    "dpd",
    "max_dpd_so_far",
    "bureau_score_current",
    "bureau_drop",
    "months_on_book",
    "remaining_months",
    "balance_to_sanction",
    "loan_to_value",
    "interest_rate",
)
CATEGORICAL = ("product",)
MIN_DEFAULTS = 50


@dataclass(frozen=True)
class Samples:
    development: pl.DataFrame
    test: pl.DataFrame
    development_dates: list[date]
    test_date: date


def _features(t: pl.DataFrame) -> pl.DataFrame:
    def mi(c: str) -> pl.Expr:
        return pl.col(c).dt.year().cast(pl.Int32) * 12 + pl.col(c).dt.month().cast(pl.Int32)

    sanction, cv = pl.col("sanctioned_amount"), pl.col("collateral_value")
    bal = pl.col("outstanding_principal")
    return t.sort("loan_id", "snapshot_date").with_columns(
        pl.col("dpd").cum_max().over("loan_id").alias("max_dpd_so_far"),
        (pl.col("bureau_score_origination") - pl.col("bureau_score_current")).alias("bureau_drop"),
        (mi("snapshot_date") - mi("sanction_date")).alias("months_on_book"),
        (mi("maturity_date") - mi("snapshot_date")).alias("remaining_months"),
        pl.when(sanction > 0).then(bal / sanction).alias("balance_to_sanction"),
        pl.when(cv > 0).then(bal / cv).alias("loan_to_value"),
    )


def _at(t: pl.DataFrame, obs: date) -> pl.DataFrame:
    end = month_end_from_index(month_index(obs) + 12)
    bad = (
        t.filter(
            (pl.col("snapshot_date") > obs)
            & (pl.col("snapshot_date") <= end)
            & pl.col("is_default")
        )
        .select("loan_id")
        .unique()
        .with_columns(pl.lit(True).alias("target"))
    )
    return (
        t.filter((pl.col("snapshot_date") == obs) & pl.col("is_default").not_())
        .join(bad, on="loan_id", how="left")
        .with_columns(pl.col("target").fill_null(False))
        .select(
            "loan_id",
            "snapshot_date",
            "segment",
            "target",
            *[pl.col(c).cast(pl.Float64) for c in NUMERIC],
            *CATEGORICAL,
        )
        .sort("loan_id")
    )


def build_samples(tape: pl.DataFrame, reporting_date: date) -> Samples:
    t = _features(tape)
    rd = month_index(reporting_date)
    test = _at(t, month_end_from_index(rd - 12))
    first = month_index(t["snapshot_date"].min())  # type: ignore[arg-type]
    dates = [month_end_from_index(i) for i in range(rd - 24, first - 1, -3)][::-1]
    if not dates:
        raise DataQualityError(
            "The challenger needs at least 25 months of loan history (12 to develop, 12 to test)"
        )
    dev = pl.concat([_at(t, d) for d in dates])
    for name, df in (("development", dev), ("test", test)):
        n = int(df["target"].sum())
        if n < MIN_DEFAULTS:
            raise DataQualityError(
                f"The challenger's {name} sample has {n} defaults; it needs {MIN_DEFAULTS}"
            )
    return Samples(dev, test, dates, month_end_from_index(rd - 12))
