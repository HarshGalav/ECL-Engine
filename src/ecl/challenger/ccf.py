"""Credit conversion factor from defaulted revolving lines (fixed 12-month horizon).

For a line that defaults at month-end d, with reference date r = d − 12 months (or the first
snapshot, if the line is younger) and undrawn amount at r above a minimum:

    CCF_i = (drawn_d − drawn_r) / (limit_r − drawn_r),   limited to [0, 1]

The product estimate is the simple mean over defaulted lines. It is a proposal: a person must
copy it to ``ead.ccf_by_product`` for it to affect any ECL.
"""

from __future__ import annotations

import polars as pl

MIN_UNDRAWN_SHARE = 0.05
SCHEMA = {
    "product": pl.String, "defaulted_lines": pl.Int64, "ccf_mean": pl.Float64,
    "ccf_median": pl.Float64, "share_at_zero": pl.Float64, "share_at_one": pl.Float64,
}  # fmt: skip


def estimate_ccf(tape: pl.DataFrame) -> pl.DataFrame:
    lines = tape.filter(pl.col("limit") > 0).sort("loan_id", "snapshot_date")
    first = (
        lines.filter(pl.col("is_default"))
        .group_by("loan_id", maintain_order=True)
        .agg(
            pl.col("snapshot_date").first().alias("d"),
            pl.col("outstanding_principal").first().alias("drawn_d"),
        )
    )
    ref = (
        lines.join(first, on="loan_id")
        .filter(
            (pl.col("snapshot_date") < pl.col("d"))
            & (pl.col("snapshot_date") >= pl.col("d").dt.offset_by("-12mo").dt.month_end())
        )
        .group_by("loan_id", maintain_order=True)
        .first()
        .with_columns((pl.col("limit") - pl.col("outstanding_principal")).alias("undrawn"))
        .filter(pl.col("undrawn") > MIN_UNDRAWN_SHARE * pl.col("limit"))
        .with_columns(
            ((pl.col("drawn_d") - pl.col("outstanding_principal")) / pl.col("undrawn"))
            .clip(0.0, 1.0)
            .alias("ccf")
        )
    )
    if ref.height == 0:
        return pl.DataFrame(schema=SCHEMA)
    return (
        ref.group_by("product")
        .agg(
            pl.len().cast(pl.Int64).alias("defaulted_lines"),
            pl.col("ccf").mean().alias("ccf_mean"),
            pl.col("ccf").median().alias("ccf_median"),
            (pl.col("ccf") == 0).mean().alias("share_at_zero"),
            (pl.col("ccf") == 1).mean().alias("share_at_one"),
        )
        .sort("product")
    )
