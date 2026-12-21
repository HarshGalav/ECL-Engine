"""Collateral (haircut) LGD (build prompt §9.6, extended per plan item K).

For default in month t with exposure EAD(t):

    CV(t)   = CV_now * (1 - decline_annual)^((t - 1) / 12)
    NRV(t)  = CV(t) * (1 - haircut) * (1 - recovery_cost_pct) * (1 + r_m)^(-ttr)
    LGD(t)  = max(lgd_floor, max(0, EAD(t) - NRV(t)) / EAD(t))

``ttr`` is the time to recovery in months for the collateral type and ``r_m`` the loan's
monthly discount rate, so LGD is measured at the default date (ADR 0004).
"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray

F64 = NDArray[np.float64]


def net_realisable_value(
    cv_now: F64,
    decline_annual: F64,
    haircut: F64,
    cost_pct: F64,
    ttr_months: F64,
    rate_m: F64,
    horizon: int,
) -> F64:
    """NRV(t) for t = 1..horizon, shape (N, horizon), discounted to the default date."""
    t = np.arange(horizon)[None, :]
    decline = np.power(1.0 - decline_annual[:, None], t / 12.0)
    df = np.power(1.0 + rate_m, -ttr_months)
    return cv_now[:, None] * decline * ((1.0 - haircut) * (1.0 - cost_pct) * df)[:, None]


def collateral_lgd(ead: F64, nrv: F64, lgd_floor: float) -> F64:
    """Elementwise LGD; zero exposure gives LGD 0 (nothing to lose)."""
    with np.errstate(divide="ignore", invalid="ignore"):
        lgd = np.where(ead > 0, np.maximum(ead - nrv, 0.0) / np.where(ead > 0, ead, 1.0), 0.0)
    return np.where(ead > 0, np.clip(np.maximum(lgd, lgd_floor), 0.0, 1.0), 0.0)
