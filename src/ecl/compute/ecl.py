"""Loan-level ECL (build prompt §9.8).

    ECL_loan = Σ_s w_s Σ_{t=1}^{T} PD_marg(s,t) · S_prepay(t) · LGD(t) · EAD(t) · DF(t)

* t counts months from the reporting date; DF(t) = (1 + r_m)^(-t) with
  r_m = (1 + EIR)^(1/12) - 1 (ADR 0004). POCI loans discount at the credit-adjusted EIR.
* T = min(12, remaining months) for Stage 1; remaining months (capped at the PD horizon)
  for Stage 2 and POCI.
* Stage 3: PD = 1, ECL = EAD_now · LGD_now, where LGD is measured at the default date
  (no second discount; ADR 0004).

All money is float64 here; :func:`to_paise` converts at the output boundary.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from ecl.ead.amortisation import ead_schedule, prepayment_survival
from ecl.lgd.collateral import collateral_lgd, net_realisable_value
from ecl.pd.term_structure import annual_to_monthly_rate, marginal

F64 = NDArray[np.float64]
I64 = NDArray[np.int64]
B = NDArray[np.bool_]
LGD_SCALAR, LGD_COLLATERAL = 0, 1
CHUNK = 10_000


def discount_factors(eir_annual: F64, horizon: int) -> F64:
    """DF(t) = (1 + r_m)^(-t), t = 1..horizon; shape (N, horizon)."""
    r_m = annual_to_monthly_rate(eir_annual)
    t = np.arange(1, horizon + 1)[None, :]
    return np.asarray(np.power(1.0 + np.asarray(r_m)[:, None], -t), dtype=np.float64)


def expected_loss_by_month(marg: F64, surv_prepay: F64, lgd: F64, ead: F64, df: F64) -> F64:
    """Elementwise product; all arrays broadcast to (N, H). Units: rupees per month."""
    return marg * surv_prepay * lgd * ead * df


def sum_to_horizon(el: F64, months: I64) -> F64:
    """Σ_{t=1}^{months_i} el[i, t]; months_i may be 0 (gives 0)."""
    cs = np.concatenate([np.zeros((el.shape[0], 1)), np.cumsum(el, axis=1)], axis=1)
    return cs[np.arange(el.shape[0]), np.clip(months, 0, el.shape[1])]


@dataclass(frozen=True)
class LoanArrays:
    """Loan attributes at the reporting date, one entry per loan (arrays of length N)."""

    segment_idx: I64
    bucket: I64
    stage: I64  # 1, 2, 3
    poci: B
    remaining: I64
    outstanding: F64
    accrued: F64
    write_off_amount: F64
    rate_m_contract: F64
    emi: F64  # NaN -> annuity
    eir_annual: F64  # ECL discount rate (credit-adjusted for POCI)
    lgd_discount_annual: F64  # rate used to discount recoveries inside LGD
    prepay_annual: F64
    revolving_ead: F64  # NaN for term loans
    lgd_method: I64  # LGD_SCALAR or LGD_COLLATERAL
    lgd_scalar: F64
    cv_now: F64
    cv_decline_annual: F64
    haircut: F64
    recovery_cost_pct: F64
    ttr_months: F64

    def take(self, idx: I64) -> LoanArrays:
        return LoanArrays(**{k: getattr(self, k)[idx] for k in self.__dataclass_fields__})


@dataclass(frozen=True)
class EclResult:
    """Per-loan outputs (length N); per-scenario arrays have shape (S, N)."""

    ecl_12m_by_scenario: F64
    ecl_lifetime_by_scenario: F64
    ecl_stage3: F64
    pd_12m_by_scenario: F64
    pd_lifetime_by_scenario: F64
    lgd_t1: F64
    ead_t1: F64
    ead_now: F64
    horizon_months: I64


def _lgd_matrix(a: LoanArrays, ead: F64, lgd_floor: float, lgd_mult: float = 1.0) -> F64:
    """LGD(t) per loan; ``lgd_mult`` scales LGD for sensitivity analysis (capped at 1)."""
    h = ead.shape[1]
    out = np.repeat(a.lgd_scalar[:, None], h, axis=1)
    coll = a.lgd_method == LGD_COLLATERAL
    if coll.any():
        r_m = np.asarray(annual_to_monthly_rate(a.lgd_discount_annual[coll]))
        nrv = net_realisable_value(
            a.cv_now[coll],
            a.cv_decline_annual[coll],
            a.haircut[coll],
            a.recovery_cost_pct[coll],
            a.ttr_months[coll],
            r_m,
            h,
        )
        out[coll] = collateral_lgd(ead[coll], nrv, lgd_floor)
    return np.minimum(out * lgd_mult, 1.0) if lgd_mult != 1.0 else out


def _chunk(a: LoanArrays, cum: F64, max_h: int, lgd_floor: float, lgd_mult: float) -> EclResult:
    """cum: (S, segments, K-1, H_max+1) cumulative PD curves by scenario."""
    n = a.stage.size
    life = np.minimum(a.remaining, max_h)
    h = int(max(life.max(initial=1), 12)) if n else 12
    h = min(h, max_h)
    ead = ead_schedule(a.outstanding, a.rate_m_contract, a.emi, life, a.accrued, h, a.revolving_ead)
    sp = prepayment_survival(a.prepay_annual, h)
    df = discount_factors(a.eir_annual, h)
    lgd = _lgd_matrix(a, ead, lgd_floor, lgd_mult)
    k1 = cum.shape[2]
    b = np.minimum(a.bucket, k1 - 1)
    m12 = np.minimum(life, 12)
    s = cum.shape[0]
    e12, elife = np.zeros((s, n)), np.zeros((s, n))
    pd12, pdl = np.zeros((s, n)), np.zeros((s, n))
    for i in range(s):
        c = cum[i, a.segment_idx, b, : h + 1]
        el = expected_loss_by_month(marginal(c), sp, lgd, ead, df)
        e12[i], elife[i] = sum_to_horizon(el, m12), sum_to_horizon(el, life)
        pd12[i] = c[np.arange(n), m12]
        pdl[i] = c[np.arange(n), life]
    ead_now = np.maximum(a.outstanding + a.accrued - a.write_off_amount, 0.0)
    lgd_now = _lgd_matrix(a, ead_now[:, None], lgd_floor, lgd_mult)[:, 0]
    s3 = np.where(a.stage == 3, ead_now * lgd_now, 0.0)
    return EclResult(e12, elife, s3, pd12, pdl, lgd[:, 0], ead[:, 0], ead_now, life)


def compute_ecl(
    a: LoanArrays, cum: F64, max_h: int, lgd_floor: float = 0.0, lgd_mult: float = 1.0
) -> EclResult:
    """Vectorised ECL in chunks of ``CHUNK`` loans (bounded memory); order preserved."""
    n = a.stage.size
    starts = range(0, n, CHUNK) if n else [0]
    parts = [
        _chunk(a.take(np.arange(i, min(i + CHUNK, n))), cum, max_h, lgd_floor, lgd_mult)
        for i in starts
    ]
    fields = EclResult.__dataclass_fields__
    return EclResult(*[np.concatenate([getattr(p, f) for p in parts], axis=-1) for f in fields])


def weighted(by_scenario: F64, weights: F64) -> F64:
    """Σ_s w_s x_s; ``weights`` must sum to 1 (asserted)."""
    if not np.isclose(weights.sum(), 1.0, atol=1e-12, rtol=0):
        raise ValueError(f"scenario weights must sum to 1, got {weights.sum()}")
    return np.asarray(weights @ by_scenario)


def final_ecl(res: EclResult, a: LoanArrays, weights: F64) -> F64:
    """Stage 1: 12-month; Stage 2 and POCI: lifetime; Stage 3: EAD·LGD."""
    e12 = weighted(res.ecl_12m_by_scenario, weights)
    el = weighted(res.ecl_lifetime_by_scenario, weights)
    lifetime = (a.stage == 2) | a.poci
    return np.where(a.stage == 3, res.ecl_stage3, np.where(lifetime, el, e12))


def to_paise(x: F64) -> I64:
    """Round rupees to integer paise (half away from zero) for storage and exact sums."""
    return np.asarray(np.sign(x) * np.floor(np.abs(x) * 100.0 + 0.5), dtype=np.int64)
