from __future__ import annotations

from datetime import date

import numpy as np
import polars as pl
import pytest

from ecl.errors import ModelError
from ecl.pd.roll_rate import (
    assert_stochastic,
    cumulative_pd,
    estimate_roll_rates,
    transition_counts,
)
from ecl.pd.term_structure import apply_pd_floor, from_hazards, hazards, marginal, scale_hazards

LABELS = ["0", "1-30", "31-60", "61-90", "default"]


def _tape(
    paths: dict[str, list[int]], end: date = date(2026, 12, 31), seg: str = "s"
) -> pl.DataFrame:
    rows = []
    for lid, buckets in paths.items():
        n = len(buckets)
        for i, b in enumerate(buckets):
            m = 12 * 2026 + 11 - (n - 1 - i)
            y, mm = divmod(m, 12)
            d = pl.date_range(date(y, mm + 1, 1), date(y, mm + 1, 1), "1mo", eager=True)[0]
            rows.append({"loan_id": lid, "segment": seg, "bucket": b, "snapshot_date": d})
    return pl.DataFrame(rows).with_columns(pl.col("snapshot_date").dt.month_end())


def test_counts_and_matrix() -> None:
    t = _tape({"a": [0, 0, 1, 2, 3, 4], "b": [0, 1, 0, 0, 0], "c": [0, 0, 0, 0, 0]})
    counts = transition_counts(t, 5, date(2026, 1, 1), date(2026, 12, 31))
    got = {(r[1], r[2]): r[3] for r in counts.iter_rows()}
    assert got == {(0, 0): 7, (0, 1): 2, (1, 2): 1, (1, 0): 1, (2, 3): 1, (3, 4): 1}
    m = estimate_roll_rates(t, LABELS, date(2026, 12, 31), 12, min_obs=1)
    p = m.segments["s"].matrix
    assert p[0, 1] == pytest.approx(2 / 9)
    assert p[1, 0] == pytest.approx(0.5)
    assert p[4, 4] == 1.0
    assert_stochastic(p)


def test_thin_rows_pooled() -> None:
    t = pl.concat(
        [
            _tape({"a": [0, 1, 2, 3, 4], "b": [0, 0, 0, 0, 0]}, seg="thin"),
            _tape({f"x{i}": [0, 1, 2, 3, 4] for i in range(20)}, seg="thick"),
        ]
    )
    m = estimate_roll_rates(t, LABELS, date(2026, 12, 31), 12, min_obs=5)
    assert 1 in m.segments["thin"].pooled_rows
    np.testing.assert_allclose(m.segments["thin"].matrix[1], m.segments["__portfolio__"].matrix[1])


def test_no_transitions_from_bucket_raises() -> None:
    t = _tape({"a": [0, 0, 0]})
    with pytest.raises(ModelError, match="No transitions observed from bucket 1"):
        estimate_roll_rates(t, LABELS, date(2026, 12, 31), 12, min_obs=1)


def test_cumulative_equals_matrix_power() -> None:
    p = np.array([[0.9, 0.08, 0.02], [0.3, 0.5, 0.2], [0, 0, 1.0]])
    cum = cumulative_pd(p, 24)
    np.testing.assert_allclose(cum[:, 12], np.linalg.matrix_power(p, 12)[:2, 2])
    assert (np.diff(cum, axis=1) >= 0).all() and cum[0, 0] == 0


def test_hazard_roundtrip_and_scaling() -> None:
    cum = cumulative_pd(np.array([[0.95, 0.05], [0, 1.0]]), 36)
    np.testing.assert_allclose(from_hazards(hazards(cum)), cum, atol=1e-14)
    up = scale_hazards(cum, np.full(36, 1.5))
    assert (up >= cum - 1e-15).all()
    assert marginal(cum).sum() == pytest.approx(cum[0, -1])


def test_pd_floor_exact() -> None:
    cum = from_hazards(np.full((2, 60), 1e-6))
    cum[1] = from_hazards(np.full(60, 0.01))
    out, mask = apply_pd_floor(cum, 0.0003)
    assert mask.tolist() == [True, False]
    assert out[0, 12] == pytest.approx(0.0003, rel=1e-12)
    np.testing.assert_array_equal(out[1], cum[1])
    zero, m0 = apply_pd_floor(np.zeros((1, 25)), 0.0003)
    assert m0[0] and zero[0, 12] == pytest.approx(0.0003, rel=1e-9)
