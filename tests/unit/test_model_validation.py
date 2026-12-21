"""Validation statistics against hand-worked values."""

from __future__ import annotations

import math

import numpy as np
import polars as pl
import pytest

from ecl.validate.model_validation import _band, auc, jeffreys_p, psi


def test_auc_known_values() -> None:
    y = np.array([False, False, True, True])
    assert auc(np.array([0.1, 0.2, 0.3, 0.4]), y) == 1.0
    assert auc(np.array([0.4, 0.3, 0.2, 0.1]), y) == 0.0
    assert auc(np.full(4, 0.5), y) == 0.5  # all ties
    # pairs (pos, neg): (.35,.1) win, (.35,.4) loss, (.8,.1) win, (.8,.4) win -> 3/4
    assert auc(np.array([0.1, 0.4, 0.35, 0.8]), y) == pytest.approx(0.75)


def test_auc_undefined_with_one_class() -> None:
    assert math.isnan(auc(np.array([0.1, 0.2]), np.array([True, True])))


def test_jeffreys_flags_understated_pd() -> None:
    # 50 defaults in 1000: a predicted 2% is far too low, 10% comfortably high
    assert jeffreys_p(50, 1000, 0.02) < 0.001
    assert jeffreys_p(50, 1000, 0.10) > 0.999
    assert jeffreys_p(50, 1000, 0.05) == pytest.approx(0.5, abs=0.05)
    assert math.isnan(jeffreys_p(0, 0, 0.05))


def test_psi_zero_for_identical_and_hand_value() -> None:
    a = pl.Series("x", ["p"] * 50 + ["q"] * 50)
    b = pl.Series("x", ["p"] * 60 + ["q"] * 40)
    assert psi(a, a) == pytest.approx(0.0, abs=1e-15)
    expected = 0.1 * math.log(0.6 / 0.5) - 0.1 * math.log(0.4 / 0.5)
    assert psi(a, b) == pytest.approx(expected)


def test_band_labels() -> None:
    df = pl.DataFrame({"s": [None, 600, 650, 799, 900]})
    out = df.select(_band(pl.col("s"), [650.0, 700.0, 800.0]).alias("b"))["b"].to_list()
    assert out == ["missing", "<650", "650-700", "700-800", ">=800"]


def test_psi_is_bit_identical_on_repeat() -> None:
    a = pl.Series("x", [f"k{i % 23}" for i in range(997)])
    b = pl.Series("x", [f"k{(i * i) % 29}" for i in range(1009)])
    assert len({psi(a, b) for _ in range(50)}) == 1
