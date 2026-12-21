from __future__ import annotations

import numpy as np
import pytest

from ecl.compute.ecl import discount_factors, sum_to_horizon, to_paise, weighted


def test_discount_factors_effective_rate() -> None:
    df = discount_factors(np.array([0.1268]), 12)
    assert df[0, 11] == pytest.approx(1 / 1.1268)


def test_sum_to_horizon() -> None:
    el = np.arange(1, 7, dtype=float).reshape(2, 3)
    np.testing.assert_allclose(sum_to_horizon(el, np.array([0, 2])), [0.0, 9.0])


def test_weights_must_sum_to_one() -> None:
    with pytest.raises(ValueError, match="sum to 1"):
        weighted(np.ones((2, 3)), np.array([0.5, 0.6]))


def test_to_paise_rounds_half_away() -> None:
    np.testing.assert_array_equal(
        to_paise(np.array([1.005000001, -2.345000001, 0.0])), [101, -235, 0]
    )
