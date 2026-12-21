"""Scenario PD curves: forward-looking adjustment, reversion and PD floor (ADR 0011, 0012).

Monthly hazard multipliers k(s, t):

* months in forecast quarter q (q < forecast_horizon_quarters): the scenario multiplier;
* then a linear glide back to 1 over ``reversion_quarters``;
* 1 afterwards (long-run, through-the-cycle).

``logit_regression``: multiplier = DR_hat(s, q) / mean(DR_hat over history).
``vasicek_z``: hazards transformed by Φ((Φ⁻¹(h) − √ρ·Z_s)/√(1−ρ)) over the same window
(Z < 0 is a downturn), blended back to TTC in the reversion period.
``none``: one scenario, "ttc", weight 1.

The PD floor (client policy floor, and for ``rbi_bank`` the regulatory floor) is then
applied to each scenario's 12-month PD per segment and bucket (ADR 0012).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import polars as pl
from numpy.typing import NDArray
from scipy.stats import norm

from ecl.config.models import ClientConfig
from ecl.config.regulatory import BankFloorsTable
from ecl.errors import ModelError
from ecl.intake.readers import Inputs
from ecl.logging import get_logger
from ecl.macro.regression import MacroFit
from ecl.pd.term_structure import apply_pd_floor, from_hazards, hazards, scale_hazards

log = get_logger(__name__)
F64 = NDArray[np.float64]


@dataclass(frozen=True)
class ScenarioCurves:
    """Cumulative PD curves per scenario: cum[s, segment, bucket, month]."""

    names: tuple[str, ...]
    weights: F64
    segments: tuple[str, ...]
    cum: F64  # (S, G, K-1, H+1)
    floored: dict[str, list[str]] = field(default_factory=dict)
    macro_fit: MacroFit | None = None
    multipliers: dict[str, F64] = field(default_factory=dict)  # monthly hazard multipliers
    ttc: F64 | None = None  # (G, K-1, H+1) through-the-cycle curves before adjustment
    pd_floor: float = 0.0  # effective annual PD floor applied to every scenario

    def weighted_cum(self) -> F64:
        return np.asarray(np.tensordot(self.weights, self.cum, axes=1))


def glide_path(quarterly: F64, horizon_months: int, reversion_quarters: int) -> F64:
    """Monthly multipliers from quarterly ones, reverting linearly to 1 (length H)."""
    monthly = np.repeat(quarterly, 3)
    rev = reversion_quarters * 3
    last = monthly[-1] if monthly.size else 1.0
    glide = last + (1.0 - last) * np.arange(1, rev + 1) / rev if rev else np.array([])
    path = np.concatenate([monthly, glide])
    out = np.ones(horizon_months)
    out[: min(path.size, horizon_months)] = path[:horizon_months]
    return out


def scenario_weights(scen: pl.DataFrame) -> tuple[tuple[str, ...], F64]:
    w = scen.group_by("scenario").agg(pl.col("weight").first()).sort("scenario")
    names = tuple(w["scenario"].to_list())
    weights = w["weight"].to_numpy().astype(np.float64)
    if not np.isclose(weights.sum(), 1.0, atol=1e-9, rtol=0):
        raise ModelError(f"Scenario weights sum to {weights.sum()}, not 1")
    return names, weights / weights.sum()


def effective_pd_floor(cfg: ClientConfig, floors: BankFloorsTable | None) -> float:
    f = cfg.regulatory.pd_floor or 0.0
    if cfg.client.framework == "rbi_bank":
        if floors is None:
            raise ModelError(
                "framework rbi_bank needs regulatory.bank_floors_file for the PD floor"
            )
        f = max(f, floors.pd_floor.value)
    return f


def _logit_multipliers(
    cfg: ClientConfig, inputs: Inputs, fit: MacroFit, names: tuple[str, ...]
) -> dict[str, F64]:
    out: dict[str, F64] = {}
    nq = cfg.macro.forecast_horizon_quarters
    for s in names:
        rows = inputs.macro_scenarios.filter(pl.col("scenario") == s).sort("quarter")
        if fit.lag_quarters:
            hist_tail = inputs.macro_history.sort("quarter").tail(fit.lag_quarters)
            rows = pl.concat(
                [hist_tail.select("quarter", *fit.drivers), rows.select("quarter", *fit.drivers)]
            )
            rows = rows.with_columns(
                pl.col(d).shift(fit.lag_quarters) for d in fit.drivers
            ).drop_nulls()
        x = rows.select(fit.drivers).to_numpy()[:nq]
        if x.shape[0] < nq:
            log.warning("macro.short_scenario", scenario=s, quarters=x.shape[0], wanted=nq)
        out[s] = fit.predict_dr(x) / fit.history_mean_dr
    return out


def _vasicek(ttc: F64, z: float, rho: float, k: F64) -> F64:
    """Hazard transform blended by weight k (1 = full PIT shift, 0 = TTC)."""
    h = np.clip(hazards(ttc), 1e-12, 1 - 1e-12)
    pit = norm.cdf((norm.ppf(h) - np.sqrt(rho) * z) / np.sqrt(1.0 - rho))
    return from_hazards(k * pit + (1.0 - k) * h)


def scenario_curves(
    cfg: ClientConfig,
    inputs: Inputs,
    segments: tuple[str, ...],
    ttc: F64,
    floors: BankFloorsTable | None,
    fit: MacroFit | None,
) -> ScenarioCurves:
    """Build per-scenario curves from TTC curves ``ttc`` of shape (G, K-1, H+1)."""
    horizon = ttc.shape[-1] - 1
    m = cfg.macro
    mults: dict[str, F64] = {}
    names: tuple[str, ...]
    if m.model == "none":
        names, weights, curves = ("ttc",), np.array([1.0]), ttc[None].copy()
    else:
        names, weights = scenario_weights(inputs.macro_scenarios)
        if m.model == "logit_regression":
            if fit is None:
                raise ModelError("logit_regression needs a fitted macro model")
            q = _logit_multipliers(cfg, inputs, fit, names)
            mults = {s: glide_path(q[s], horizon, m.reversion_quarters) for s in names}
            curves = np.stack([scale_hazards(ttc, mults[s]) for s in names])
        else:
            missing = [s for s in names if s not in m.vasicek_z_by_scenario]
            if missing:
                raise ModelError(f"macro.vasicek_z_by_scenario has no Z for scenarios {missing}")
            k = glide_path(np.ones(m.forecast_horizon_quarters), horizon, m.reversion_quarters)
            curves = np.stack(
                [_vasicek(ttc, m.vasicek_z_by_scenario[s], m.vasicek_rho, k) for s in names]
            )
    floor = effective_pd_floor(cfg, floors)
    floored: dict[str, list[str]] = {}
    for i, s in enumerate(names):
        curves[i], mask = apply_pd_floor(curves[i], floor)
        floored[s] = [f"{segments[g]}:bucket{b}" for g, b in zip(*np.nonzero(mask), strict=True)]
        if floored[s]:
            log.info("pd.floor_applied", scenario=s, floor=floor, rows=floored[s])
    return ScenarioCurves(names, weights, segments, curves, floored, fit, mults, ttc, floor)
