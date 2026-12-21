"""Default flag and DPD bucket per loan-month, shared by staging and PD estimation.

Using one definition for both keeps the PD model's "default" identical to Stage 3
(Ind AS 109 B5.5.37: default definition consistent with internal credit risk management).
"""

from __future__ import annotations

import itertools

import polars as pl

from ecl.config.models import DefaultDefinition, PdConfig


def months_since(col: str) -> pl.Expr:
    """Whole calendar months from ``col`` to ``snapshot_date`` (null if ``col`` is null)."""
    return (pl.col("snapshot_date").dt.year() - pl.col(col).dt.year()) * 12 + (
        pl.col("snapshot_date").dt.month().cast(pl.Int32) - pl.col(col).dt.month().cast(pl.Int32)
    )


def restructured_impaired_expr(dd: DefaultDefinition) -> pl.Expr:
    """Restructured within the last ``restructured_impaired_months`` months."""
    if not dd.include_restructured_impaired:
        return pl.lit(False)
    recent = months_since("restructure_date") < dd.restructured_impaired_months
    return (pl.col("restructured_flag") & recent.fill_null(True)).fill_null(False)


def default_reason_exprs(dd: DefaultDefinition) -> dict[str, pl.Expr]:
    """Named loan-level default triggers (all must be evaluated on a loan-month row)."""
    dpd_cmp = (
        pl.col("dpd") > dd.dpd_threshold
        if dd.comparison == "gt"
        else pl.col("dpd") >= dd.dpd_threshold
    )
    reasons = {
        "dpd_default": dpd_cmp,
        "npa_class": pl.col("asset_classification").is_in(dd.npa_classes),
        "restructured_impaired": restructured_impaired_expr(dd),
    }
    if dd.include_written_off:
        reasons["written_off"] = pl.col("write_off_flag").fill_null(False)
    return reasons


def add_default_flag(tape: pl.DataFrame, dd: DefaultDefinition) -> pl.DataFrame:
    """Add ``is_default`` (bool). Borrower-level default spreads it across a borrower."""
    reasons = default_reason_exprs(dd)
    out = tape.with_columns(pl.any_horizontal(list(reasons.values())).alias("is_default"))
    if dd.borrower_level_default:
        out = out.with_columns(
            pl.col("is_default").any().over(["borrower_id", "snapshot_date"]).alias("is_default")
        )
    return out


def add_bucket(tape: pl.DataFrame, pd_cfg: PdConfig) -> pl.DataFrame:
    """Add integer ``bucket``: index of the DPD band; defaulted rows go to the last bucket."""
    edges = pd_cfg.dpd_buckets
    last = len(edges) - 1
    b = pl.lit(0, dtype=pl.Int8)
    for i, lo in enumerate(edges[1:], start=1):
        b = pl.when(pl.col("dpd") >= lo).then(pl.lit(i, dtype=pl.Int8)).otherwise(b)
    b = pl.when(pl.col("is_default")).then(pl.lit(last, dtype=pl.Int8)).otherwise(b)
    return tape.with_columns(b.alias("bucket"))


def bucket_labels(pd_cfg: PdConfig) -> list[str]:
    e = pd_cfg.dpd_buckets
    labels = [f"{lo}-{hi - 1}" if hi - 1 > lo else f"{lo}" for lo, hi in itertools.pairwise(e)]
    return [*labels, f"default ({e[-1]}+)"]
