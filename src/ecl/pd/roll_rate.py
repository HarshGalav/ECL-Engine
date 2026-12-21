"""Roll-rate (Markov) PD: monthly transition matrices over DPD buckets (build prompt §9.4).

For each modelling segment, count month-on-month bucket transitions for loans observed at
both consecutive month-ends inside the estimation window. Loans that close between two
month-ends are excluded from the denominator, so ``P`` is conditional on staying on
book; prepayment enters ECL separately (ADR 0003). The default bucket is absorbing.

Cumulative PD from bucket ``b`` after ``n`` months is ``(P^n)[b, default]``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import numpy as np
import polars as pl
from numpy.typing import NDArray

from ecl.dates import month_end_from_index, month_index
from ecl.errors import ModelError
from ecl.logging import get_logger

log = get_logger(__name__)
F64 = NDArray[np.float64]
ROW_SUM_TOL = 1e-12


@dataclass(frozen=True)
class SegmentMatrix:
    segment: str
    counts: NDArray[np.int64]  # (K-1, K) observed transitions from non-default buckets
    matrix: F64  # (K, K) row-stochastic, default row absorbing
    pooled_rows: tuple[int, ...]  # rows replaced by the portfolio row (too few observations)


@dataclass(frozen=True)
class RollRateModel:
    labels: tuple[str, ...]
    window_start: date
    window_end: date
    segments: dict[str, SegmentMatrix] = field(default_factory=dict)

    @property
    def k(self) -> int:
        return len(self.labels)


def transition_counts(tape: pl.DataFrame, k: int, start: date, end: date) -> pl.DataFrame:
    """Counts of (segment, from_bucket, to_bucket) for consecutive month-ends in window.

    ``tape`` needs loan_id, snapshot_date, segment and bucket. A pair counts if both
    month-ends fall in ``[start, end]`` and are exactly one calendar month apart.
    """
    t = tape.filter(pl.col("snapshot_date").is_between(start, end)).select(
        "loan_id",
        "segment",
        "bucket",
        (
            pl.col("snapshot_date").dt.year().cast(pl.Int32) * 12
            + pl.col("snapshot_date").dt.month().cast(pl.Int32)
            - 1
        ).alias("mi"),
    )
    nxt = t.select("loan_id", (pl.col("mi") - 1).alias("mi"), pl.col("bucket").alias("to"))
    pairs = t.join(nxt, on=["loan_id", "mi"], how="inner").filter(pl.col("bucket") < k - 1)
    return (
        pairs.group_by("segment", pl.col("bucket").alias("from"), "to")
        .agg(pl.len().cast(pl.Int64).alias("n"))
        .sort("segment", "from", "to")
    )


def _counts_array(df: pl.DataFrame, k: int) -> NDArray[np.int64]:
    arr = np.zeros((k - 1, k), np.int64)
    for f, t, n in df.select("from", "to", "n").iter_rows():
        arr[int(f), int(t)] += int(n)
    return arr


def _normalise(
    counts: NDArray[np.int64], pooled: F64 | None, min_obs: int
) -> tuple[F64, tuple[int, ...]]:
    k = counts.shape[1]
    p = np.zeros((k, k))
    pooled_rows: list[int] = []
    for i in range(k - 1):
        n = counts[i].sum()
        if n >= min_obs or pooled is None:
            if n == 0:
                raise ModelError(
                    f"No transitions observed from bucket {i} in the portfolio; "
                    "the history window is too short or the bucket edges are too fine."
                )
            p[i] = counts[i] / n
        else:
            p[i] = pooled[i]
            pooled_rows.append(i)
    p[k - 1, k - 1] = 1.0
    return p, tuple(pooled_rows)


def estimate_roll_rates(
    tape: pl.DataFrame,
    labels: list[str],
    reporting_date: date,
    history_months: int,
    min_obs: int,
) -> RollRateModel:
    """Estimate one matrix per segment, plus the portfolio matrix used for pooling."""
    k = len(labels)
    # history_months transitions need history_months + 1 month-ends.
    start = month_end_from_index(month_index(reporting_date) - history_months)
    counts = transition_counts(tape, k, start, reporting_date)
    portfolio_counts = _counts_array(counts, k)
    portfolio, _ = _normalise(portfolio_counts, None, 1)
    model = RollRateModel(tuple(labels), start, reporting_date)
    for seg in sorted(tape["segment"].unique().to_list()):
        c = _counts_array(counts.filter(pl.col("segment") == seg), k)
        p, pooled = _normalise(c, portfolio, min_obs)
        assert_stochastic(p)
        model.segments[seg] = SegmentMatrix(seg, c, p, pooled)
        if pooled:
            log.warning("pd.rows_pooled", segment=seg, rows=list(pooled), min_obs=min_obs)
    model.segments["__portfolio__"] = SegmentMatrix(
        "__portfolio__", portfolio_counts, portfolio, ()
    )
    return model


def assert_stochastic(p: F64) -> None:
    if np.any(p < 0) or not np.allclose(p.sum(axis=1), 1.0, atol=ROW_SUM_TOL, rtol=0):
        raise ModelError(
            f"Transition matrix rows must be non-negative and sum to 1: {p.sum(axis=1)}"
        )
    if p[-1, -1] != 1.0:
        raise ModelError("Default bucket must be absorbing")


def cumulative_pd(p: F64, horizon: int) -> F64:
    """``cum[b, n] = (P^n)[b, default]`` for n = 0..horizon; shape (K-1, horizon+1)."""
    k = p.shape[0]
    cum = np.zeros((k - 1, horizon + 1))
    state = np.eye(k)[: k - 1]
    for n in range(1, horizon + 1):
        state = state @ p
        cum[:, n] = state[:, k - 1]
    return np.maximum.accumulate(np.clip(cum, 0.0, 1.0), axis=1)
