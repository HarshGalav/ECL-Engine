"""Model validation outputs (build prompt §17), produced with every run.

Backtest window: observation date O = reporting date − 12 months. Loans performing at O
are followed to the reporting date; the outcome is default at any month-end in (O, D].

* **Calibration**: predicted 12-month PD at O (current through-the-cycle model, capped at the
  loan's remaining term, by segment and DPD bucket at O) vs observed default rate. Today's
  macro scenarios describe future quarters, so they are not applied to a past year.
  One-sided Jeffreys test: p = BetaCDF(PD_pred; d + ½, n − d + ½). A small p
  (< 5%) means the observed rate is significantly above prediction (PD understated).
* **Discrimination**: AUC (ties averaged) and Gini = 2·AUC − 1 of predicted PD.
* **Staging quality**: 12-month default rate by stage at O; share of defaults that were
  in Stage 1 at O (skipped Stage 2).
* **Stability**: PSI of DPD bucket, product and bureau-score band between the start of
  the estimation window (development sample) and the reporting date.

The model is estimated on data that overlaps this window, so this is an *in-sample*
backtest; it is labelled as such. ECL-vs-realised-loss backtesting needs the run from a
year earlier; :mod:`ecl.validate.backtest` re-creates that run and reports it.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import numpy as np
import polars as pl
from numpy.typing import NDArray
from scipy.stats import beta

from ecl.dates import month_end_from_index, month_index
from ecl.engine import EngineResult
from ecl.staging.stage import LifetimePdLookup, add_remaining_months, stage_as_of

F64 = NDArray[np.float64]
PSI_FLOOR = 1e-4


@dataclass(frozen=True)
class ValidationResult:
    observation_date: date | None
    calibration_segment: pl.DataFrame
    calibration_bucket: pl.DataFrame
    staging_quality: pl.DataFrame
    psi: pl.DataFrame
    summary: dict[str, float | int | str | None] = field(default_factory=dict)


def jeffreys_p(defaults: int, n: int, pd_pred: float) -> float:
    """P(true default rate <= predicted | data) under the Jeffreys prior."""
    if n == 0:
        return float("nan")
    return float(beta.cdf(pd_pred, defaults + 0.5, n - defaults + 0.5))


def auc(score: F64, outcome: NDArray[np.bool_]) -> float:
    """Area under the ROC curve via the rank-sum statistic, ties averaged."""
    pos, neg = int(outcome.sum()), int((~outcome).sum())
    if pos == 0 or neg == 0:
        return float("nan")
    order = np.argsort(score, kind="mergesort")
    ranks = np.empty(score.size)
    s = score[order]
    i = 0
    while i < s.size:
        j = i
        while j + 1 < s.size and s[j + 1] == s[i]:
            j += 1
        ranks[order[i : j + 1]] = 0.5 * (i + j) + 1.0
        i = j + 1
    return float((ranks[outcome].sum() - pos * (pos + 1) / 2) / (pos * neg))


def psi(expected: pl.Series, actual: pl.Series) -> float:
    """Population stability index between two categorical distributions."""
    e = expected.value_counts(normalize=True, name="e").rename({expected.name: "k"})
    a = actual.value_counts(normalize=True, name="a").rename({actual.name: "k"})
    j = e.join(a, on="k", how="full", coalesce=True).fill_null(0.0).sort("k")
    ev = np.maximum(j["e"].to_numpy(), PSI_FLOOR)
    av = np.maximum(j["a"].to_numpy(), PSI_FLOOR)
    return float(((av - ev) * np.log(av / ev)).sum())


def _calibration(df: pl.DataFrame, by: str) -> pl.DataFrame:
    g = (
        df.group_by(by)
        .agg(
            pl.len().alias("loans"),
            pl.col("defaulted").sum().alias("defaults"),
            pl.col("pd_pred").mean().alias("predicted_pd"),
        )
        .sort(by)
    )
    return g.with_columns(
        (pl.col("defaults") / pl.col("loans")).alias("observed_dr"),
        pl.struct("defaults", "loans", "predicted_pd")
        .map_elements(
            lambda r: jeffreys_p(r["defaults"], r["loans"], r["predicted_pd"]),
            return_dtype=pl.Float64,
        )
        .alias("jeffreys_p"),
    ).with_columns((pl.col("jeffreys_p") < 0.05).alias("pd_understated_5pct"))


def _band(score: pl.Expr, edges: list[float]) -> pl.Expr:
    """Label scores by band edges: '<650', '650-700', ..., '>=800', or 'missing'."""
    mids = [f"{a:.0f}-{b:.0f}" for a, b in itertools.pairwise(edges)]
    labels = [f"<{edges[0]:.0f}", *mids, f">={edges[-1]:.0f}"]
    out: Any = pl.when(score.is_null()).then(pl.lit("missing"))
    for i, e in enumerate(edges):
        out = out.when(score < e).then(pl.lit(labels[i]))
    result: pl.Expr = out.otherwise(pl.lit(labels[-1]))
    return result


def validate_model(res: EngineResult) -> ValidationResult:
    rd = res.cfg.client.reporting_date
    obs = month_end_from_index(month_index(rd) - 12)
    t = res.tape
    empty = pl.DataFrame()
    psi_df = _stability(res)
    if t.filter(pl.col("snapshot_date") == obs).height == 0:
        return ValidationResult(
            None, empty, empty, empty, psi_df, {"note": "less than 12 months of history"}
        )
    at_o = t.filter((pl.col("snapshot_date") == obs) & pl.col("is_default").not_())
    later = t.filter((pl.col("snapshot_date") > obs) & pl.col("is_default"))
    defaulted = later.select("loan_id").unique().with_columns(pl.lit(True).alias("defaulted"))
    df = at_o.join(defaulted, on="loan_id", how="left").with_columns(
        pl.col("defaulted").fill_null(False)
    )
    lookup = LifetimePdLookup(res.curves.segments, res.curves.weighted_cum())
    seg_pos = {s: i for i, s in enumerate(lookup.segments)}
    seg = np.array([seg_pos[s] for s in df["segment"].to_list()], np.int64)
    bucket = np.minimum(df["bucket"].to_numpy().astype(np.int64), lookup.cum.shape[1] - 1)
    months = np.minimum(add_remaining_months(df)["remaining_months"].to_numpy(), 12)
    ttc = res.curves.ttc if res.curves.ttc is not None else lookup.cum
    pd12 = LifetimePdLookup(lookup.segments, ttc).lifetime_pd(seg, bucket, months)
    df = df.with_columns(pl.Series("pd_pred", pd12))
    stages = stage_as_of(t, obs, res.cfg, lookup).select("loan_id", "stage")
    sq_base = df.join(stages, on="loan_id", how="left")
    sq = (
        sq_base.group_by("stage")
        .agg(pl.len().alias("loans"), pl.col("defaulted").sum().alias("defaults"))
        .sort("stage")
        .with_columns((pl.col("defaults") / pl.col("loans")).alias("default_rate_12m"))
    )
    n_def = int(df["defaulted"].sum())
    skipped = int(sq_base.filter(pl.col("defaulted") & (pl.col("stage") == 1)).height)
    a = auc(pd12, df["defaulted"].to_numpy())
    summary: dict[str, float | int | str | None] = {
        "observation_date": str(obs),
        "loans_observed": df.height,
        "defaults_observed": n_def,
        "predicted_defaults": float(pd12.sum()),
        "auc": a,
        "gini": 2 * a - 1,
        "share_of_defaults_from_stage1": skipped / n_def if n_def else None,
        "backtest_type": "in-sample (model estimated on overlapping data)",
    }
    return ValidationResult(
        obs, _calibration(df, "segment"), _calibration(df, "bucket"), sq, psi_df, summary
    )


def _stability(res: EngineResult) -> pl.DataFrame:
    t = res.tape
    dev_date = res.roll_rates.window_start
    if t.filter(pl.col("snapshot_date") == dev_date).height == 0:
        dev_date = t["snapshot_date"].min()  # type: ignore[assignment]
    dev = t.filter(pl.col("snapshot_date") == dev_date)
    cur = t.filter(pl.col("snapshot_date") == res.cfg.client.reporting_date)
    edges = [650.0, 700.0, 750.0, 800.0]
    rows = []
    for name, expr in (
        ("dpd_bucket", pl.col("bucket").cast(pl.String)),
        ("product", pl.col("product")),
        ("bureau_score_band", _band(pl.col("bureau_score_current"), edges)),
    ):
        v = psi(dev.select(expr.alias("x"))["x"], cur.select(expr.alias("x"))["x"])
        flag = "stable" if v < 0.1 else ("monitor" if v < 0.25 else "significant shift")
        rows.append((name, str(dev_date), v, flag))
    return pl.DataFrame(
        rows, schema=["variable", "development_date", "psi", "assessment"], orient="row"
    )
