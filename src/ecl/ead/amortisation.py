"""Exposure at default over the remaining life (build prompt §9.7).

Month t = 1..T counts from the reporting date. Default "in month t" happens before that
month's instalment is paid, so the exposure is the balance at the start of the month:

    B(0) = outstanding principal at the reporting date
    B(t) = max(B(t-1) * (1 + r_m) - EMI, 0)          r_m = contract rate / 12 (nominal)
    EAD(t) = B(t-1) + accrued_interest                (accrued only if configured)

The contract rate is a nominal annual rate compounded monthly (assumption A-004), so the
monthly contract rate is ``rate / 12``. If EMI is missing it is the annuity that clears
B(0) over the remaining term. Bullet loans (EMI = interest only) keep B constant until
maturity. Revolving lines: ``EAD = drawn + CCF * max(limit - drawn, 0)`` (+ accrued),
constant over the remaining life.

Prepayment (ADR 0003) is a separate survival factor ``S_prepay(t) = (1 - p_m)^(t-1)``,
``p_m = 1 - (1 - prepayment_rate_annual)^(1/12)``.
"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray

F64 = NDArray[np.float64]
I64 = NDArray[np.int64]


def annuity_emi(balance: F64, rate_m: F64, months: I64) -> F64:
    """Level instalment clearing ``balance`` over ``months`` at monthly rate ``rate_m``."""
    n = np.maximum(months, 1).astype(np.float64)
    with np.errstate(divide="ignore", invalid="ignore"):
        emi = balance * rate_m / (1.0 - (1.0 + rate_m) ** (-n))
    return np.where(rate_m > 0, emi, balance / n)


def ead_schedule(
    outstanding: F64,
    rate_m: F64,
    emi: F64,
    remaining: I64,
    accrued: F64,
    horizon: int,
    revolving_ead: F64 | None = None,
) -> F64:
    """EAD matrix of shape (N, horizon); zero after each loan's remaining term.

    ``emi`` may contain NaN, replaced by the annuity over ``remaining``.
    ``revolving_ead`` (NaN for term loans) overrides the schedule with a constant.
    """
    n = outstanding.shape[0]
    emi_f = np.where(np.isnan(emi), annuity_emi(outstanding, rate_m, remaining), emi)
    out = np.zeros((n, horizon))
    bal = outstanding.astype(np.float64).copy()
    for t in range(horizon):
        out[:, t] = bal
        bal = np.maximum(bal * (1.0 + rate_m) - emi_f, 0.0)
    out += accrued[:, None]
    if revolving_ead is not None:
        rev = ~np.isnan(revolving_ead)
        out[rev] = (revolving_ead[rev] + accrued[rev])[:, None]
    alive = np.arange(1, horizon + 1)[None, :] <= remaining[:, None]
    return np.where(alive, out, 0.0)


def revolving_ead(drawn: F64, limit: F64, ccf: F64) -> F64:
    """``drawn + CCF * max(limit - drawn, 0)``; NaN where limit or CCF is missing."""
    return np.where(
        np.isnan(limit) | np.isnan(ccf), np.nan, drawn + ccf * np.maximum(limit - drawn, 0.0)
    )


def monthly_prepayment(rate_annual: F64) -> F64:
    return 1.0 - np.power(1.0 - rate_annual, 1.0 / 12.0)


def prepayment_survival(rate_annual: F64, horizon: int) -> F64:
    """``S_prepay(t) = (1 - p_m)^(t-1)`` for t = 1..horizon; shape (N, horizon)."""
    p_m = monthly_prepayment(rate_annual)
    t = np.arange(horizon)[None, :]
    return np.power(1.0 - p_m[:, None], t)
