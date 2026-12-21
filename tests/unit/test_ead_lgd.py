from __future__ import annotations

from datetime import date

import numpy as np
import polars as pl
import pytest

from ecl.config.models import LgdConfig
from ecl.ead.amortisation import annuity_emi, ead_schedule, prepayment_survival, revolving_ead
from ecl.lgd.collateral import collateral_lgd, net_realisable_value
from ecl.lgd.workout import workout_lgd


def test_annuity_clears_balance() -> None:
    b, r, n = np.array([100_000.0]), np.array([0.01]), np.array([24])
    emi = annuity_emi(b, r, n)
    sched = ead_schedule(b, r, emi, n, np.zeros(1), 30)
    assert sched[0, 0] == 100_000.0
    assert sched[0, 23] == pytest.approx(emi[0] / 1.01, rel=1e-9)  # last instalment's principal
    assert (sched[0, 24:] == 0).all()
    assert annuity_emi(np.array([1200.0]), np.array([0.0]), np.array([12]))[0] == 100.0


def test_bullet_accrued_and_revolving() -> None:
    b = np.array([50_000.0, 10_000.0])
    sched = ead_schedule(
        b,
        np.array([0.01, 0.01]),
        np.array([500.0, np.nan]),
        np.array([6, 3]),
        np.array([200.0, 0.0]),
        8,
        revolving_ead(b, np.array([np.nan, 20_000.0]), np.array([np.nan, 0.5])),
    )
    np.testing.assert_allclose(sched[0, :6], 50_200.0)
    np.testing.assert_allclose(sched[1, :3], 15_000.0)
    assert (sched[1, 3:] == 0).all()


def test_prepayment_survival() -> None:
    s = prepayment_survival(np.array([0.0, 0.12]), 13)
    assert (s[0] == 1).all()
    assert s[1, 0] == 1.0 and s[1, 12] == pytest.approx(0.88)


def test_collateral_lgd() -> None:
    nrv = net_realisable_value(
        np.array([100.0]),
        np.array([0.0]),
        np.array([0.2]),
        np.array([0.0]),
        np.array([0.0]),
        np.array([0.0]),
        2,
    )
    lgd = collateral_lgd(np.array([[100.0, 0.0]]), nrv, 0.0)
    assert lgd[0, 0] == pytest.approx(0.2) and lgd[0, 1] == 0.0
    assert collateral_lgd(np.array([[50.0]]), np.array([[80.0]]), 0.05)[0, 0] == 0.05


def _wtape() -> pl.DataFrame:
    rows = []
    for lid, d_month in (("a", 1), ("b", 2), ("c", 20)):
        for m in range(1, 25):
            rows.append(
                {
                    "loan_id": lid,
                    "segment": "s",
                    "snapshot_date": date(2024 + (m - 1) // 12, (m - 1) % 12 + 1, 1),
                    "is_default": m >= d_month + 1,
                    "outstanding_principal": 1000.0,
                    "accrued_interest": 0.0,
                    "eir": 0.0,
                    "interest_rate": 0.12,
                }
            )
    return pl.DataFrame(rows).with_columns(pl.col("snapshot_date").dt.month_end())


def test_workout_lgd_complete_windows_only() -> None:
    rec = pl.DataFrame(
        {
            "loan_id": ["a", "b", "c"],
            "default_date": [date(2024, 2, 29), date(2024, 3, 31), date(2025, 9, 30)],
            "cashflow_date": [date(2024, 6, 30), date(2024, 8, 31), date(2025, 12, 31)],
            "amount": [600.0, 300.0, 999.0],
            "source": ["borrower"] * 3,
            "collection_cost": [100.0, 0, 0],
        }
    )
    cfg = LgdConfig(workout_window_months=12)
    res = workout_lgd(_wtape(), rec, date(2025, 12, 31), cfg)
    lgd = dict(zip(res.loan_level["loan_id"], res.loan_level["lgd"], strict=True))
    assert lgd == {"a": pytest.approx(0.5), "b": pytest.approx(0.7)}  # c's workout still open
    assert res.segment_lgd["s"] == (pytest.approx(0.6), 2)


def test_workout_lgd_does_not_depend_on_recovery_row_order() -> None:
    """Float sums are order-dependent; the result must be bit-identical for any file order."""
    n = 40
    rec = pl.DataFrame(
        {
            "loan_id": ["a"] * n,
            "default_date": [date(2024, 2, 29)] * n,
            "cashflow_date": [date(2024, 3 + i % 9, 1 + i % 28) for i in range(n)],
            # amounts from paise to crores: these sums are the most order-sensitive
            "amount": [10.0 ** (-2 + (i * 7) % 10) * (1 + i / 7) for i in range(n)],
            "source": ["borrower"] * n,
            "collection_cost": [0.01 * i for i in range(n)],
        }
    )
    cfg = LgdConfig(workout_window_months=12)
    ref = workout_lgd(_wtape(), rec, date(2025, 12, 31), cfg).loan_level
    for seed in range(10):
        shuffled = rec.sample(fraction=1.0, shuffle=True, seed=seed)
        assert workout_lgd(_wtape(), shuffled, date(2025, 12, 31), cfg).loan_level.equals(ref)
