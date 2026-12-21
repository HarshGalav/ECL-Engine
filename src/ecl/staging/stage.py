"""Stage allocation (build prompt §9.3).

Raw indicators are evaluated on every loan-month; probation then looks back in time:

* **Stage 3** if the loan meets the default definition at any of the last ``N3`` month-ends
  (``N3 = cure_probation_months.stage3_to_2``, at least the current month). So a loan leaves
  Stage 3 only after ``N3`` consecutive non-default month-ends.
* **Stage 2** if, at the reporting date, any SICR trigger fires; or any per-month Stage 2
  trigger fired in the last ``N2`` month-ends (``N2 = stage2_to_1``); or the loan was in
  default within the last ``N3 + N2`` month-ends (a cured Stage 3 loan passes through
  Stage 2 before reaching Stage 1).
* **Stage 1** otherwise.

POCI loans keep their stage for disclosure but are flagged; ECL for them is always lifetime.

SICR lifetime-PD test (ADR 0010): current lifetime PD for the remaining term is compared
with the lifetime PD a performing (bucket 0) loan of the same segment and remaining term
would have, i.e. origination credit quality projected over the remaining term. Both
relative and absolute thresholds must be exceeded.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import numpy as np
import polars as pl
from numpy.typing import NDArray

from ecl.config.models import ClientConfig
from ecl.dates import month_end_from_index, month_index
from ecl.staging.default import default_reason_exprs, restructured_impaired_expr

F64 = NDArray[np.float64]


@dataclass(frozen=True)
class LifetimePdLookup:
    """Cumulative PD curves by segment for SICR: cum[seg_idx, bucket, months]."""

    segments: tuple[str, ...]
    cum: F64  # (S, K-1, H+1)

    def lifetime_pd(
        self, seg: NDArray[np.int64], bucket: NDArray[np.int64], months: NDArray[np.int64]
    ) -> F64:
        h = self.cum.shape[2] - 1
        return self.cum[seg, bucket, np.clip(months, 1, h)]


def _mi(col: str) -> pl.Expr:
    return pl.col(col).dt.year().cast(pl.Int32) * 12 + pl.col(col).dt.month().cast(pl.Int32) - 1


def _stage2_month_triggers(cfg: ClientConfig) -> dict[str, pl.Expr]:
    st = cfg.staging
    dpd2 = (
        pl.col("dpd") > st.stage2_dpd_threshold
        if st.stage2_comparison == "gt"
        else pl.col("dpd") >= st.stage2_dpd_threshold
    )
    trig: dict[str, pl.Expr] = {"dpd_backstop": dpd2}
    if st.sicr.restructured_non_impaired:
        trig["restructured"] = pl.col("restructured_flag") & ~restructured_impaired_expr(
            cfg.default_definition
        )
    if st.sicr.watchlist:
        trig["watchlist"] = pl.col("watchlist_flag")
    if st.sicr.bureau_score_drop is not None:
        drop = pl.col("bureau_score_origination") - pl.col("bureau_score_current")
        trig["bureau_drop"] = (drop >= st.sicr.bureau_score_drop).fill_null(False)
    return {k: v.fill_null(False) for k, v in trig.items()}


def _pd_trigger(
    rows: pl.DataFrame, cfg: ClientConfig, lookup: LifetimePdLookup | None
) -> pl.Series:
    sicr = cfg.staging.sicr
    if lookup is None or (
        sicr.lifetime_pd_relative_increase is None and sicr.lifetime_pd_absolute_increase is None
    ):
        return pl.Series("pd_increase", [False] * rows.height)
    seg_pos = {s: i for i, s in enumerate(lookup.segments)}
    seg = np.array([seg_pos[s] for s in rows["segment"].to_list()], np.int64)
    k1 = lookup.cum.shape[1]
    bucket = np.minimum(rows["bucket"].to_numpy().astype(np.int64), k1 - 1)
    rem = rows["remaining_months"].to_numpy().astype(np.int64)
    cur = lookup.lifetime_pd(seg, bucket, rem)
    ref = lookup.lifetime_pd(seg, np.zeros_like(bucket), rem)
    ok = np.ones(rows.height, bool)
    if sicr.lifetime_pd_relative_increase is not None:
        ok &= cur > sicr.lifetime_pd_relative_increase * ref
    if sicr.lifetime_pd_absolute_increase is not None:
        ok &= (cur - ref) > sicr.lifetime_pd_absolute_increase
    non_default = rows["bucket"].to_numpy() < k1
    return pl.Series("pd_increase", ok & non_default)


def add_remaining_months(df: pl.DataFrame) -> pl.DataFrame:
    """Whole months from snapshot to maturity, at least 1 (past-maturity loans get 1)."""
    rem = _mi("maturity_date") - _mi("snapshot_date")
    return df.with_columns(
        pl.max_horizontal(rem, pl.lit(1)).cast(pl.Int64).alias("remaining_months")
    )


def stage_as_of(
    tape: pl.DataFrame, as_of: date, cfg: ClientConfig, lookup: LifetimePdLookup | None
) -> pl.DataFrame:
    """Stage every loan present at ``as_of``.

    ``tape`` needs the canonical loan-tape columns plus ``is_default``, ``bucket`` and
    ``segment``. Returns one row per loan with ``stage`` (1/2/3), ``poci`` and ``triggers``
    (list of trigger names that put the loan in its stage).
    """
    st = cfg.staging
    n3 = max(st.cure_probation_months.stage3_to_2, 1)
    n2 = st.cure_probation_months.stage2_to_1
    lookback = max(n3 + n2, st.sicr.sma_history_months or 0, 1)
    end = month_index(as_of)
    hist = add_remaining_months(
        tape.filter(
            pl.col("snapshot_date").is_between(month_end_from_index(end - lookback + 1), as_of)
        )
    ).with_columns((pl.lit(end) - _mi("snapshot_date")).alias("age"))
    m2 = _stage2_month_triggers(cfg)
    hist = hist.with_columns(**m2).with_columns(_pd_trigger(hist, cfg, lookup))
    names2 = [*m2, "pd_increase"]
    hist = hist.with_columns(pl.any_horizontal(names2).alias("raw2"))
    sma_n = st.sicr.sma_history_months
    first_sma1 = cfg.pd.dpd_buckets[2] if len(cfg.pd.dpd_buckets) > 2 else 31
    look = hist.group_by("loan_id").agg(
        (pl.col("is_default") & (pl.col("age") < n3)).any().alias("prob3"),
        (pl.col("is_default") & (pl.col("age") < n3 + n2)).any().alias("cured3"),
        (pl.col("raw2") & (pl.col("age") < n2)).any().alias("prob2"),
        ((pl.col("dpd") >= first_sma1) & (pl.col("age") < (sma_n or 0))).any().alias("sma_history"),
    )
    reasons3 = default_reason_exprs(cfg.default_definition)
    cur = hist.filter(pl.col("age") == 0).join(look, on="loan_id", how="left")
    cur = cur.with_columns(**{f"d_{k}": v.fill_null(False) for k, v in reasons3.items()})
    if not sma_n:
        cur = cur.with_columns(pl.lit(False).alias("sma_history"))
    trig3 = [pl.when(pl.col(f"d_{k}")).then(pl.lit(k)) for k in reasons3]
    trig3.append(pl.when(pl.col("prob3") & ~pl.col("is_default")).then(pl.lit("stage3_probation")))
    trig2 = [pl.when(pl.col(k)).then(pl.lit(k)) for k in [*names2, "sma_history"]]
    trig2 += [
        pl.when(pl.col("prob2") & ~pl.col("raw2")).then(pl.lit("stage2_probation")),
        pl.when(pl.col("cured3")).then(pl.lit("cured_from_stage3_probation")),
    ]
    is3 = pl.col("prob3")
    is2 = pl.col("raw2") | pl.col("sma_history") | pl.col("prob2") | pl.col("cured3")
    stage = pl.when(is3).then(3).when(is2).then(2).otherwise(1).cast(pl.Int8)
    t3 = pl.concat_list(trig3).list.drop_nulls()
    t2 = pl.concat_list(trig2).list.drop_nulls()
    triggers = (
        pl.when(is3).then(t3).when(is2).then(t2).otherwise(pl.lit([], dtype=pl.List(pl.String)))
    )
    return cur.select(
        "loan_id",
        "segment",
        "bucket",
        "dpd",
        "remaining_months",
        stage.alias("stage"),
        pl.col("poci_flag").alias("poci"),
        triggers.alias("triggers"),
    ).sort("loan_id")


def transfer_matrix(prior: pl.DataFrame, current: pl.DataFrame) -> pl.DataFrame:
    """Counts of loans by (prior stage, current stage), with 'new' and 'derecognised'."""
    p = prior.select("loan_id", pl.col("stage").cast(pl.String).alias("from_stage"))
    c = current.select("loan_id", pl.col("stage").cast(pl.String).alias("to_stage"))
    j = p.join(c, on="loan_id", how="full", coalesce=True).with_columns(
        pl.col("from_stage").fill_null("new"), pl.col("to_stage").fill_null("derecognised")
    )
    return (
        j.group_by("from_stage", "to_stage")
        .agg(pl.len().alias("loans"))
        .sort("from_stage", "to_stage")
    )
