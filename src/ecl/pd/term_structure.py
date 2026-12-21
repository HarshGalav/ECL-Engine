"""PD term structures: cumulative / marginal PD curves and hazard-based adjustments.

Conventions (months from the reporting date, t = 1..H):

* ``cum[t]``  cumulative PD by end of month t (cum[0] = 0), non-decreasing.
* ``S(t) = 1 - cum[t]`` survival (not defaulted).
* ``marg[t] = cum[t] - cum[t-1] = S(t-1) - S(t)``: unconditional probability of
  defaulting in month t.
* ``h[t] = marg[t] / S(t-1)``: conditional monthly hazard.

Adjustments (macro scenarios, PD floor) scale *hazards* rather than cumulative PDs, so the
adjusted curve stays a valid, non-decreasing PD curve bounded by 1.
"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray

F64 = NDArray[np.float64]
MIN_MEANINGFUL_PD = 1e-12


def marginal(cum: F64) -> F64:
    """Marginal PD for t = 1..H from cum of shape (..., H+1); returns shape (..., H)."""
    return np.diff(cum, axis=-1)


def hazards(cum: F64) -> F64:
    surv_prev = 1.0 - cum[..., :-1]
    marg = marginal(cum)
    with np.errstate(divide="ignore", invalid="ignore"):
        h = np.where(surv_prev > 0, marg / np.where(surv_prev > 0, surv_prev, 1.0), 1.0)
    return np.clip(h, 0.0, 1.0)


def _log_surv(h: F64) -> F64:
    """Cumulative log-survival Σ log(1 - h); log1p keeps precision for tiny hazards."""
    with np.errstate(divide="ignore"):
        return np.cumsum(np.log1p(-np.clip(h, 0.0, 1.0)), axis=-1)


def from_hazards(h: F64) -> F64:
    """Cumulative PD (..., H+1) from hazards (..., H): ``cum = 1 - Π(1 - h)``.

    Computed as ``-expm1(Σ log1p(-h))`` so small PDs keep full relative precision.
    """
    cum = -np.expm1(_log_surv(h))
    zeros = np.zeros((*h.shape[:-1], 1))
    return np.concatenate([zeros, cum], axis=-1)


def scale_hazards(cum: F64, multipliers: F64) -> F64:
    """Multiply monthly hazards by ``multipliers`` (length H, broadcast over rows)."""
    return from_hazards(np.clip(hazards(cum) * multipliers, 0.0, 1.0))


def _pd12(first: F64, c: float) -> float:
    return float(-np.expm1(_log_surv(first * c)[-1]))


def apply_pd_floor(cum: F64, floor_annual: float) -> tuple[F64, NDArray[np.bool_]]:
    """Raise rows whose 12-month PD is below ``floor_annual`` to exactly the floor.

    The row's hazards are all multiplied by one constant ``c`` (found by bisection) so that
    the 12-month PD equals the floor; the lifetime curve is scaled consistently. A row with
    zero hazard in the first year gets a flat hazard ``1 - (1 - floor)^(1/12)``.
    Returns (floored cum, mask of rows that were floored).
    """
    if floor_annual < MIN_MEANINGFUL_PD:  # below float64 resolution: treat as no floor
        return cum, np.zeros(cum.shape[:-1], bool)
    h = hazards(cum)
    pd12 = cum[..., min(12, cum.shape[-1] - 1)]
    mask = pd12 < floor_annual
    if not mask.any():
        return cum, mask
    out_h = h.copy()
    flat = float(-np.expm1(np.log1p(-floor_annual) / 12.0))
    for idx in zip(*np.nonzero(mask), strict=True):
        row = h[idx]
        first = row[:12]
        if first.sum() <= 0:
            out_h[idx] = np.maximum(row, flat)
            continue
        lo, hi = 1.0, 2.0
        while _pd12(first, hi) < floor_annual:
            hi *= 2.0
        for _ in range(200):
            mid = 0.5 * (lo + hi)
            if _pd12(first, mid) < floor_annual:
                lo = mid
            else:
                hi = mid
        out_h[idx] = np.clip(row * hi, 0.0, 1.0)
    out = cum.copy()
    out[mask] = from_hazards(out_h[mask])  # rows above the floor stay bit-identical
    return out, mask


def annual_to_monthly_rate(rate_annual: float | F64) -> float | F64:
    """Effective conversion: ``(1 + r_a)^(1/12) - 1``."""
    return np.power(1.0 + np.asarray(rate_annual, dtype=np.float64), 1.0 / 12.0) - 1.0
