"""Product definitions for the synthetic loan-tape generator.

All numbers here are *synthetic* parameters chosen to give a realistic-looking book
(roughly 1-4% annual default rates, faster cures for secured products). They are not
calibrated to any real lender and must never be used as model parameters.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray


@dataclass(frozen=True)
class ProductSpec:
    """Synthetic behaviour of one product.

    ``arrears_probs[m]`` gives, for a loan with ``m`` overdue instalments (m = 0..3), the
    monthly probabilities of [full cure, pay two instalments (m-1), pay one (stay), miss
    (m+1)]. Four overdue instalments (DPD > 90) is default and absorbing.
    """

    name: str
    secured: bool
    collateral_type: str
    term_months: tuple[int, int]
    amount_inr: tuple[float, float]
    rate_annual: tuple[float, float]
    bullet: bool
    arrears_probs: tuple[tuple[float, float, float, float], ...]
    prepay_annual: float
    ltv: float
    collateral_depreciation_annual: float
    recovery_lag_months: tuple[int, int]
    collateral_sale_haircut: tuple[float, float]
    unsecured_recovery_beta: tuple[float, float]
    collection_cost_pct: tuple[float, float]
    mix: float

    def arrears_matrix(self) -> NDArray[np.float64]:
        m = np.asarray(self.arrears_probs, dtype=np.float64)
        if not np.allclose(m.sum(axis=1), 1.0):
            raise ValueError(f"{self.name}: arrears_probs rows must sum to 1")
        return m


PRODUCTS: tuple[ProductSpec, ...] = (
    ProductSpec(
        name="vehicle",
        secured=True,
        collateral_type="vehicle",
        term_months=(36, 60),
        amount_inr=(300_000, 1_500_000),
        rate_annual=(0.10, 0.16),
        bullet=False,
        arrears_probs=(
            (0.98, 0.0, 0.0, 0.02),
            (0.55, 0.0, 0.25, 0.20),
            (0.35, 0.15, 0.20, 0.30),
            (0.25, 0.10, 0.15, 0.50),
        ),
        prepay_annual=0.08,
        ltv=0.85,
        collateral_depreciation_annual=0.15,
        recovery_lag_months=(5, 12),
        collateral_sale_haircut=(0.25, 0.55),
        unsecured_recovery_beta=(2.0, 5.0),
        collection_cost_pct=(0.03, 0.08),
        mix=0.45,
    ),
    ProductSpec(
        name="personal",
        secured=False,
        collateral_type="none",
        term_months=(12, 36),
        amount_inr=(50_000, 500_000),
        rate_annual=(0.14, 0.24),
        bullet=False,
        arrears_probs=(
            (0.97, 0.0, 0.0, 0.03),
            (0.50, 0.0, 0.25, 0.25),
            (0.30, 0.15, 0.20, 0.35),
            (0.20, 0.10, 0.15, 0.55),
        ),
        prepay_annual=0.10,
        ltv=0.0,
        collateral_depreciation_annual=0.0,
        recovery_lag_months=(1, 24),
        collateral_sale_haircut=(0.0, 0.0),
        unsecured_recovery_beta=(1.5, 4.5),
        collection_cost_pct=(0.05, 0.12),
        mix=0.35,
    ),
    ProductSpec(
        name="gold",
        secured=True,
        collateral_type="gold",
        term_months=(6, 12),
        amount_inr=(20_000, 300_000),
        rate_annual=(0.09, 0.14),
        bullet=True,
        arrears_probs=(
            (0.988, 0.0, 0.0, 0.012),
            (0.60, 0.0, 0.20, 0.20),
            (0.40, 0.15, 0.20, 0.25),
            (0.30, 0.10, 0.20, 0.40),
        ),
        prepay_annual=0.0,
        ltv=0.75,
        collateral_depreciation_annual=0.0,
        recovery_lag_months=(2, 4),
        collateral_sale_haircut=(0.05, 0.20),
        unsecured_recovery_beta=(2.0, 5.0),
        collection_cost_pct=(0.01, 0.03),
        mix=0.20,
    ),
)

STATES = ("Maharashtra", "Karnataka", "Tamil Nadu", "Uttar Pradesh", "Gujarat", "Rajasthan")
