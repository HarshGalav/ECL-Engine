"""Gradient-boosting challenger with SHAP explanations (optional extra ``ml``)."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import polars as pl
from numpy.typing import NDArray

from ecl.challenger.samples import NUMERIC
from ecl.errors import ConfigError

F64 = NDArray[np.float64]


@dataclass(frozen=True)
class GbmResult:
    pd_test: F64
    shap_summary: pl.DataFrame


def _matrix(df: pl.DataFrame, products: list[str]) -> F64:
    num = df.select(NUMERIC).fill_null(np.nan).to_numpy()
    p = df["product"].to_list()
    return np.column_stack([num, *[np.array([x == k for x in p], float) for k in products]])


def fit_gbm(dev: pl.DataFrame, test: pl.DataFrame, seed: int) -> GbmResult:
    """Fit on ``dev``, score ``test``. SHAP values are in log-odds of default."""
    try:
        import shap
        from sklearn.ensemble import HistGradientBoostingClassifier
    except ImportError as exc:
        raise ConfigError("The GBM challenger needs extra packages: uv sync --extra ml") from exc
    products = sorted(dev["product"].unique().to_list())
    x, xt = _matrix(dev, products), _matrix(test, products)
    model = HistGradientBoostingClassifier(
        max_iter=200, learning_rate=0.05, max_leaf_nodes=15, min_samples_leaf=100,
        l2_regularization=1.0, early_stopping=False, random_state=seed,
    ).fit(x, dev["target"].to_numpy())  # fmt: skip
    values = np.asarray(shap.TreeExplainer(model).shap_values(xt))
    names = [*NUMERIC, *[f"product = {p}" for p in products]]
    summary = pl.DataFrame(
        {
            "variable": names,
            "mean_abs_shap": np.abs(values).mean(axis=0),
            "correlation_with_value": [_corr(xt[:, j], values[:, j]) for j in range(len(names))],
        }
    ).sort("mean_abs_shap", "variable", descending=[True, False])
    return GbmResult(np.asarray(model.predict_proba(xt)[:, 1]), summary)


def _corr(a: F64, b: F64) -> float | None:
    """Direction of effect: > 0 means a higher value raises the PD. None if undefined."""
    ok = ~np.isnan(a)
    if ok.sum() < 3 or np.ptp(a[ok]) == 0 or np.ptp(b[ok]) == 0:
        return None
    return float(np.corrcoef(a[ok], b[ok])[0, 1])
