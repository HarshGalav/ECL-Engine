"""Property tests (build prompt §13): invariants that must hold for any valid input."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import numpy as np
import polars as pl
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from hypothesis.extra.numpy import arrays

from ecl.compute.ecl import LGD_COLLATERAL, LGD_SCALAR, LoanArrays, compute_ecl, final_ecl
from ecl.config.models import ClientConfig, Segmentation, SegmentRule
from ecl.pd.roll_rate import assert_stochastic, cumulative_pd
from ecl.pd.term_structure import apply_pd_floor, scale_hazards
from ecl.segment.assign import assign_segments
from tests.helpers import loan_history, tape

SETTINGS = settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
H = 60


@st.composite
def stochastic_matrix(draw: st.DrawFn, k: int = 5) -> np.ndarray:
    raw = draw(arrays(np.float64, (k - 1, k), elements=st.floats(0.0, 1.0)))
    raw[:, 0] += 1e-3  # avoid all-zero rows
    p = np.zeros((k, k))
    p[: k - 1] = raw / raw.sum(axis=1, keepdims=True)
    p[k - 1, k - 1] = 1.0
    return p


@st.composite
def portfolio(draw: st.DrawFn) -> tuple[LoanArrays, np.ndarray]:
    n = draw(st.integers(1, 12))
    p = draw(stochastic_matrix())
    cum = np.stack([cumulative_pd(p, H), cumulative_pd(p, H)])[:, None]  # (S=2, G=1, K-1, H+1)
    f = lambda lo, hi: np.array(draw(st.lists(st.floats(lo, hi), min_size=n, max_size=n)))  # noqa: E731
    i = lambda lo, hi: np.array(draw(st.lists(st.integers(lo, hi), min_size=n, max_size=n)))  # noqa: E731
    out = f(1_000, 5_000_000)
    a = LoanArrays(
        segment_idx=np.zeros(n, np.int64),
        bucket=i(0, 3),
        stage=i(1, 3),
        poci=np.array(draw(st.lists(st.booleans(), min_size=n, max_size=n))),
        remaining=i(1, H),
        outstanding=out,
        accrued=f(0, 10_000),
        write_off_amount=np.zeros(n),
        rate_m_contract=f(0.001, 0.03),
        emi=np.full(n, np.nan),
        eir_annual=f(0.0, 0.4),
        lgd_discount_annual=f(0.0, 0.4),
        prepay_annual=f(0.0, 0.5),
        revolving_ead=np.full(n, np.nan),
        lgd_method=np.array(
            draw(st.lists(st.sampled_from([LGD_SCALAR, LGD_COLLATERAL]), min_size=n, max_size=n))
        ),
        lgd_scalar=f(0.0, 1.0),
        cv_now=f(0.0, 6_000_000),
        cv_decline_annual=f(0.0, 0.3),
        haircut=f(0.0, 1.0),
        recovery_cost_pct=f(0.0, 0.2),
        ttr_months=f(0, 36),
    )
    return a, cum


W = np.array([0.6, 0.4])


@SETTINGS
@given(portfolio())
def test_ecl_non_negative_and_lifetime_ge_12m(pc: tuple[LoanArrays, np.ndarray]) -> None:
    a, cum = pc
    r = compute_ecl(a, cum, H)
    assert (final_ecl(r, a, W) >= 0).all()
    assert (r.ecl_lifetime_by_scenario >= r.ecl_12m_by_scenario - 1e-9).all()


@SETTINGS
@given(portfolio(), st.floats(1.0, 3.0))
def test_higher_pd_never_lowers_ecl(pc: tuple[LoanArrays, np.ndarray], k: float) -> None:
    """Holds when loss severity does not rise over time, so collateral is held constant here.

    With falling collateral it is not a theorem: see the test below (ADR 0018).
    """
    a, cum = pc
    a = replace(a, cv_decline_annual=np.zeros_like(a.cv_decline_annual))
    up = np.stack([scale_hazards(c, np.full(H, k)) for c in cum.reshape(-1, *cum.shape[2:])])
    up = up.reshape(cum.shape)
    base = final_ecl(compute_ecl(a, cum, H), a, W)
    high = final_ecl(compute_ecl(a, up, H), a, W)
    assert (high >= base - 1e-6).all()


def test_earlier_default_can_lower_ecl_when_collateral_falls() -> None:
    """Collateral covers the loan in month 1 but not in month 2, so a higher PD that moves
    default into month 1 lowers ECL. Worked by hand: EAD 100 (interest only), CV 110 falling
    to 55 in month 2 gives severity 0 then 45; marginal PD (.5, .25) -> (.8, .16)."""
    one = np.ones(1)
    a = LoanArrays(
        segment_idx=np.zeros(1, np.int64), bucket=np.zeros(1, np.int64),
        stage=np.full(1, 2, np.int64), poci=np.zeros(1, bool), remaining=np.full(1, 2, np.int64),
        outstanding=100.0 * one, accrued=0.0 * one, write_off_amount=0.0 * one,
        rate_m_contract=0.0 * one, emi=0.0 * one, eir_annual=0.0 * one,
        lgd_discount_annual=0.0 * one, prepay_annual=0.0 * one, revolving_ead=np.nan * one,
        lgd_method=np.full(1, LGD_COLLATERAL, np.int64), lgd_scalar=0.0 * one, cv_now=110.0 * one,
        cv_decline_annual=(1 - 0.5**12) * one, haircut=0.0 * one, recovery_cost_pct=0.0 * one,
        ttr_months=0.0 * one,
    )  # fmt: skip

    def ecl(h: float) -> float:
        cum = (1 - (1 - h) ** np.arange(H + 1))[None, None, None, :].repeat(4, axis=2)
        return float(final_ecl(compute_ecl(a, cum, H), a, np.ones(1))[0])

    assert abs(ecl(0.5) - 0.25 * 45) < 1e-9
    assert abs(ecl(0.8) - 0.16 * 45) < 1e-9


@SETTINGS
@given(portfolio(), st.floats(0.0, 0.5))
def test_higher_lgd_never_lowers_ecl(pc: tuple[LoanArrays, np.ndarray], bump: float) -> None:
    a, cum = pc
    worse = replace(
        a,
        lgd_scalar=np.minimum(a.lgd_scalar + bump, 1.0),
        haircut=np.minimum(a.haircut + bump, 1.0),
    )
    assert (
        final_ecl(compute_ecl(worse, cum, H), worse, W)
        >= final_ecl(compute_ecl(a, cum, H), a, W) - 1e-6
    ).all()


@SETTINGS
@given(stochastic_matrix(), st.one_of(st.just(0.0), st.floats(1e-8, 0.05)))
def test_curves_valid(p: np.ndarray, floor: float) -> None:
    assert_stochastic(p)
    cum = cumulative_pd(p, 120)
    assert (np.diff(cum, axis=1) >= 0).all() and (cum >= 0).all() and (cum <= 1).all()
    floored, _ = apply_pd_floor(cum, floor)
    assert (np.diff(floored, axis=1) >= -1e-15).all()
    assert (floored[:, 12] >= floor * (1 - 1e-9)).all()


@SETTINGS
@given(
    st.lists(
        st.tuples(st.sampled_from(["vehicle", "personal", "gold", "home"]), st.booleans()),
        min_size=1,
        max_size=40,
    )
)
def test_every_loan_in_exactly_one_segment(loans: list[tuple[str, bool]]) -> None:
    df = pl.DataFrame(
        {
            "loan_id": [str(i) for i in range(len(loans))],
            "product": [p for p, _ in loans],
            "secured_flag": [s for _, s in loans],
        }
    )
    seg = Segmentation(
        segments=[
            SegmentRule(name="veh", filter="product == 'vehicle' and secured_flag"),
            SegmentRule(name="unsec", filter="not secured_flag"),
        ],
        fallback_segment="other",
    )
    out = assign_segments(df, seg)
    assert out.height == df.height and out["segment"].null_count() == 0


@settings(
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
@given(st.lists(st.lists(st.integers(0, 120), min_size=1, max_size=14), min_size=1, max_size=8))
def test_every_loan_exactly_one_stage(template_cfg: ClientConfig, paths: list[list[int]]) -> None:
    from ecl.staging.default import add_bucket, add_default_flag
    from ecl.staging.stage import stage_as_of

    end = date(2026, 12, 31)
    rows = [r for i, p in enumerate(paths) for r in loan_history(f"L{i}", end, p)]
    t = add_bucket(add_default_flag(tape(rows), template_cfg.default_definition), template_cfg.pd)
    out = stage_as_of(t.with_columns(pl.lit("s").alias("segment")), end, template_cfg, None)
    assert out.height == len(paths)
    assert set(out["stage"].to_list()) <= {1, 2, 3}
    # a loan currently in default is always Stage 3
    cur_default = {f"L{i}" for i, p in enumerate(paths) if p[-1] > 90}
    s3 = set(out.filter(pl.col("stage") == 3)["loan_id"].to_list())
    assert cur_default <= s3


@SETTINGS
@given(
    st.lists(
        st.tuples(
            st.sampled_from(["new", "continuing", "derecognised", "write-off"]),
            st.integers(1, 3),
            st.integers(1, 3),
            st.lists(st.integers(0, 10**9), min_size=5, max_size=5),
        ),
        min_size=1,
        max_size=30,
    ),
    st.integers(0, 10**8),
    st.integers(0, 10**8),
)
def test_waterfall_reconciles_exactly(
    loans: list[tuple[str, int, int, list[int]]], ov0: int, ov1: int
) -> None:
    from ecl.explain.waterfall import _steps

    rows = []
    for i, (cat, ps, cs, (pm_raw, la, lb, lc, cm_raw)) in enumerate(loans):
        pm = 0 if cat == "new" else pm_raw
        cm = 0 if cat == "derecognised" else cm_raw
        cont = cat == "continuing"
        rows.append(
            {
                "loan_id": str(i),
                "category": cat,
                "prior_stage": None if cat == "new" else ps,
                "stage": None if cat == "derecognised" else cs,
                "prior_model": pm,
                "current_model": cm,
                "write_offs": cm - pm if cat == "write-off" else 0,
                "derecognition": -pm if cat == "derecognised" else 0,
                "new_originations": cm if cat == "new" else 0,
                "exposure_and_ageing": la - pm if cont else 0,
                # stage effect only exists when the stage changed
                "stage_transfer": (lb - la) if cont and ps != cs else 0,
                "parameter_changes": (lc - (lb if ps != cs else la)) if cont else 0,
                "macro_scenario_changes": cm - lc if cont else 0,
            }
        )
    df = pl.DataFrame(rows)
    prior = {
        "final_ecl_paise": int(df["prior_model"].sum()) + ov0,
        "overlays_paise": ov0,
        "floor_topup_paise": 0,
    }
    cur = {
        "final_ecl_paise": int(df["current_model"].sum()) + ov1,
        "overlays_paise": ov1,
        "floor_topup_paise": 0,
    }
    steps = _steps(df, prior, cur)
    amounts = steps["amount_paise"].to_list()
    assert sum(amounts[:-1]) == amounts[-1] == cur["final_ecl_paise"]
