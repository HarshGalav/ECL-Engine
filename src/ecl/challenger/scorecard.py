"""Weight-of-evidence logistic scorecard.

    WoE(bin) = ln( (good_bin + ½) / (goods + ½) ) − ln( (bad_bin + ½) / (bads + ½) )
    IV = Σ_bin (good share − bad share) · WoE
    logit PD = β0 + Σ_j β_j · WoE_j        (β_j < 0: safer bins have positive WoE)

Numeric variables are cut at development-sample quintiles; missing values are their own bin.
Variables with IV < 0.02 are left out, then variables with β >= 0 are removed one at a time.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass

import numpy as np
import polars as pl
import statsmodels.api as sm
from numpy.typing import NDArray

from ecl.challenger.samples import CATEGORICAL, NUMERIC
from ecl.errors import ModelError

F64 = NDArray[np.float64]
MIN_IV = 0.02
QUANTILES = (0.2, 0.4, 0.6, 0.8)


@dataclass(frozen=True)
class Scorecard:
    edges: dict[str, list[float]]
    woe: dict[str, dict[str, float]]  # variable -> bin label -> WoE
    iv: dict[str, float]
    params: dict[str, float]  # "const" and one per kept variable
    pvalues: dict[str, float]
    bins: pl.DataFrame

    def predict(self, df: pl.DataFrame) -> F64:
        """12-month PD. A category not seen in development gets WoE 0 (the average)."""
        z = np.full(df.height, self.params["const"])
        for v in self.params:
            if v != "const":
                z += self.params[v] * _woe_values(df, v, self.edges.get(v), self.woe[v])
        return np.asarray(1.0 / (1.0 + np.exp(-z)))


def _labels(df: pl.DataFrame, v: str, edges: list[float] | None) -> pl.Series:
    if edges is None:
        return df[v].cast(pl.String).fill_null("missing")
    idx = np.searchsorted(np.array(edges), df[v].fill_null(np.nan).to_numpy(), side="left")
    names = [f"<= {edges[0]:.6g}"]
    names += [f"{a:.6g} to {b:.6g}" for a, b in itertools.pairwise(edges)]
    names.append(f"> {edges[-1]:.6g}")
    out = [names[i] for i in idx]
    miss = df[v].is_null().to_list()
    return pl.Series(["missing" if m else o for o, m in zip(out, miss, strict=True)])


def _woe_values(df: pl.DataFrame, v: str, edges: list[float] | None, woe: dict[str, float]) -> F64:
    return np.array([woe.get(x, 0.0) for x in _labels(df, v, edges).to_list()])


def _bin_table(lab: pl.Series, y: pl.Series, v: str) -> pl.DataFrame:
    g = (
        pl.DataFrame({"bin": lab, "y": y})
        .group_by("bin")
        .agg(pl.len().alias("loans"), pl.col("y").sum().alias("defaults"))
        .sort("bin")
    )
    bad, good = pl.col("defaults"), pl.col("loans") - pl.col("defaults")
    gs, bs = (good + 0.5) / (good.sum() + 0.5), (bad + 0.5) / (bad.sum() + 0.5)
    return g.with_columns(
        pl.lit(v).alias("variable"),
        (bad / pl.col("loans")).alias("default_rate"),
        (gs.log() - bs.log()).alias("woe"),
        ((gs - bs) * (gs.log() - bs.log())).alias("iv"),
    )


def fit_scorecard(dev: pl.DataFrame) -> Scorecard:
    edges: dict[str, list[float]] = {}
    tables, woe, iv = [], {}, {}
    for v in (*NUMERIC, *CATEGORICAL):
        e = None
        if v in NUMERIC:
            vals = dev[v].drop_nulls().to_numpy()
            if vals.size == 0:
                continue
            e = sorted({float(q) for q in np.quantile(vals, QUANTILES, method="lower")})
            edges[v] = e
        t = _bin_table(_labels(dev, v, e), dev["target"], v)
        tables.append(t)
        woe[v] = dict(zip(t["bin"], t["woe"], strict=True))
        iv[v] = float(t["iv"].sum())
    kept = [v for v in woe if iv[v] >= MIN_IV]
    y = dev["target"].to_numpy().astype(np.float64)
    while kept:
        x = np.column_stack(
            [np.ones(dev.height), *[_woe_values(dev, v, edges.get(v), woe[v]) for v in kept]]
        )
        fit = sm.GLM(y, x, family=sm.families.Binomial()).fit()
        names = ["const", *kept]
        params = dict(zip(names, (float(b) for b in fit.params), strict=True))
        wrong = [v for v in kept if params[v] >= 0]
        if not wrong:
            pvals = dict(zip(names, (float(b) for b in fit.pvalues), strict=True))
            return Scorecard(edges, woe, iv, params, pvals, pl.concat(tables))
        kept.remove(max(wrong, key=lambda v: params[v]))
    raise ModelError("No variable separates good from bad loans; the scorecard cannot be built")
