"""Macro model for forward-looking PD (build prompt §9.5, ADR 0011).

Fits a binomial GLM with logit link on quarterly portfolio default rates:

    logit(DR_q) = a + Σ_k b_k · x_{k, q - lag}

where DR_q = (loans entering default in quarter q) / (loans performing at the start of q).
Using counts (binomial GLM weighted by the number at risk) handles quarters with zero
defaults, which an OLS on logit(DR) cannot.

The scenario multiplier for quarter q is ``DR_hat(scenario, q) / mean(DR_hat over the
history window)``: the transition matrices are estimated over the same window, so they
represent average conditions in it (ADR 0011).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import polars as pl
import statsmodels.api as sm
from numpy.typing import NDArray
from statsmodels.stats.stattools import durbin_watson

from ecl.dates import quarter_label
from ecl.errors import ModelError
from ecl.logging import get_logger

log = get_logger(__name__)
F64 = NDArray[np.float64]


@dataclass(frozen=True)
class MacroFit:
    drivers: tuple[str, ...]
    lag_quarters: int
    params: dict[str, float]
    pvalues: dict[str, float]
    pseudo_r2: float
    durbin_watson: float
    n_quarters: int
    history_mean_dr: float
    data: pl.DataFrame  # quarter, at_risk, defaults, dr, fitted, drivers...
    warnings: list[str] = field(default_factory=list)

    def predict_dr(self, x: F64) -> F64:
        """Fitted default rate for rows of driver values (same order as ``drivers``)."""
        beta = np.array([self.params[d] for d in self.drivers])
        eta = self.params["const"] + x @ beta
        return np.asarray(1.0 / (1.0 + np.exp(-eta)), dtype=np.float64)


def quarterly_default_rates(tape: pl.DataFrame) -> pl.DataFrame:
    """Per quarter: loans performing at the start, and how many default during it."""
    t = tape.select("loan_id", "snapshot_date", "is_default").with_columns(
        pl.col("snapshot_date").map_elements(quarter_label, return_dtype=pl.String).alias("quarter")
    )
    s = t.sort("loan_id", "snapshot_date").with_columns(
        prev=pl.col("is_default").shift(1).over("loan_id"),
        prev_q=pl.col("quarter").shift(1).over("loan_id"),
    )
    pairs = s.filter(pl.col("prev").is_not_null() & pl.col("prev").not_())
    # A loan is at risk in quarter q if it was performing at the month-end before any of
    # q's month-ends; count each loan once per quarter, defaulting if it entered default.
    per = pairs.group_by("quarter", "loan_id").agg(pl.col("is_default").any().alias("d"))
    return (
        per.group_by("quarter")
        .agg(pl.len().alias("at_risk"), pl.col("d").sum().alias("defaults"))
        .with_columns((pl.col("defaults") / pl.col("at_risk")).alias("dr"))
        .sort("quarter")
    )


def fit_macro_with_signs(
    dr: pl.DataFrame,
    history: pl.DataFrame,
    drivers: list[str],
    lag: int,
    expected_signs: dict[str, int],
) -> MacroFit:
    """Fit, then drop wrong-sign drivers one at a time (highest p-value first) and refit.

    A coefficient whose sign contradicts economic intuition (e.g. higher GDP growth
    raising defaults) usually reflects collinearity in a short sample; keeping it would
    make the downside scenario *reduce* ECL. Each drop is recorded in ``warnings``.
    """
    current = list(drivers)
    dropped: list[str] = []
    while True:
        fit = fit_macro(dr, history, current, lag)
        wrong = [
            d
            for d in current
            if d in expected_signs and np.sign(fit.params[d]) != expected_signs[d]
        ]
        if not wrong:
            break
        worst = max(wrong, key=lambda d: fit.pvalues[d])
        current.remove(worst)
        dropped.append(
            f"Driver '{worst}' dropped: fitted sign {np.sign(fit.params[worst]):+.0f} "
            f"contradicts expected {expected_signs[worst]:+d}."
        )
        if not current:
            raise ModelError(
                "Every macro driver had the wrong sign; the macro model is not usable. "
                "Review the drivers, or use macro.model: vasicek_z or none."
            )
    for w in dropped:
        log.warning("macro.driver_dropped", message=w)
    return MacroFit(**{**fit.__dict__, "warnings": [*dropped, *fit.warnings]})


def fit_macro(dr: pl.DataFrame, history: pl.DataFrame, drivers: list[str], lag: int) -> MacroFit:
    h = history.sort("quarter").with_columns(pl.col(d).shift(lag) for d in drivers)
    data = dr.join(h, on="quarter", how="inner").drop_nulls(drivers).sort("quarter")
    warnings: list[str] = []
    if data.height < len(drivers) + 3:
        raise ModelError(
            f"Only {data.height} quarters with both default rates and macro data; need at "
            f"least {len(drivers) + 3} for {len(drivers)} drivers. Use fewer drivers, "
            "a longer history, or macro.model: vasicek_z / none."
        )
    if data.height < 20:
        warnings.append(
            f"Short macro history ({data.height} quarters): coefficients are imprecise."
        )
    x = sm.add_constant(data.select(drivers).to_numpy(), has_constant="add")
    y = np.column_stack(
        [data["defaults"].to_numpy(), (data["at_risk"] - data["defaults"]).to_numpy()]
    )
    res = sm.GLM(y, x, family=sm.families.Binomial()).fit()
    names = ["const", *drivers]
    params = {n: float(v) for n, v in zip(names, res.params, strict=True)}
    pvalues = {n: float(v) for n, v in zip(names, res.pvalues, strict=True)}
    fitted = np.asarray(res.fittedvalues, dtype=np.float64)
    resid = data["dr"].to_numpy() - fitted
    pseudo = float(1.0 - res.deviance / res.null_deviance) if res.null_deviance > 0 else 0.0
    for d in drivers:
        if pvalues[d] > 0.10:
            warnings.append(f"Driver '{d}' not significant at 10% (p = {pvalues[d]:.3f}).")
    fit = MacroFit(
        tuple(drivers),
        lag,
        params,
        pvalues,
        pseudo,
        float(durbin_watson(resid)),
        data.height,
        float(fitted.mean()),
        data.with_columns(pl.Series("fitted", fitted)),
        warnings,
    )
    for w in warnings:
        log.warning("macro.fit_warning", message=w)
    return fit
