"""``ecl challenger``: compare benchmark PDs with the booked method, out of time."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import polars as pl
from numpy.typing import NDArray

from ecl.audit.hashing import canonical_json, hash_tree
from ecl.audit.manifest import read_manifest
from ecl.challenger.ccf import estimate_ccf
from ecl.challenger.gbm import fit_gbm
from ecl.challenger.samples import Samples, build_samples
from ecl.challenger.scorecard import fit_scorecard
from ecl.challenger.vintage import cohort_curves, vintage_curves
from ecl.config import load_client_config
from ecl.engine import EngineResult, run_engine
from ecl.errors import DataQualityError, ReproducibilityError
from ecl.intake.readers import Inputs, load_inputs
from ecl.logging import get_logger
from ecl.run import ARCHIVED_CONFIG, Regulatory, load_regulatory
from ecl.validate.backtest import at_observation
from ecl.validate.model_validation import auc, jeffreys_p, psi

log = get_logger(__name__)
F64 = NDArray[np.float64]
LABEL = "Benchmark only. These models are not used in the booked ECL."


def _metrics(name: str, pd12: F64, y: NDArray[np.bool_]) -> dict[str, float | str | int]:
    a, n, d = auc(pd12, y), int(y.size), int(y.sum())
    return {
        "model": name,
        "loans": n,
        "defaults": d,
        "predicted_defaults": float(pd12.sum()),
        "auc": a,
        "gini": 2 * a - 1,
        "brier": float(((pd12 - y) ** 2).mean()),
        "jeffreys_p": jeffreys_p(d, n, float(pd12.mean())),
    }


def _booked_pd(old: EngineResult, samples: Samples) -> F64:
    """12-month PD of the booked method, estimated at the test date on earlier data only."""
    j = samples.test.select("loan_id").join(
        old.loans.select("loan_id", "pd_12m"), on="loan_id", how="left"
    )
    if j["pd_12m"].null_count():
        raise DataQualityError("Some test loans have no booked PD at the test date")
    return j["pd_12m"].to_numpy()


def _calibration(pds: dict[str, F64], y: NDArray[np.bool_]) -> pl.DataFrame:
    """Predicted vs observed default rate by decile of each model's PD."""
    rows = []
    for name, p in pds.items():
        order = np.argsort(p, kind="mergesort")
        for k, idx in enumerate(np.array_split(order, 10), start=1):
            rows.append((name, k, idx.size, float(p[idx].mean()), float(y[idx].mean())))
    cols = ["model", "decile", "loans", "predicted_pd", "observed_dr"]
    return pl.DataFrame(rows, schema=cols, orient="row")


def _score_psi(dev: F64, test: F64) -> float:
    edges = np.unique(np.quantile(dev, np.linspace(0.1, 0.9, 9)))
    a, b = (pl.Series("x", np.searchsorted(edges, v)) for v in (dev, test))
    return psi(a, b)


def _write(out: Path, name: str, df: pl.DataFrame) -> None:
    df.write_csv(out / name, float_precision=10)


def challenger_run(run_dir: Path) -> pl.DataFrame:
    """Fit, test and write everything to ``run_dir/challenger``; returns the comparison table.

    Reads the run's archive only. The run's outputs, digest and sign-off are untouched.
    """
    manifest = read_manifest(run_dir / "manifest.json")
    config = run_dir / "config" / ARCHIVED_CONFIG
    cfg = load_client_config(config)
    reg: Regulatory = load_regulatory(cfg, config)
    inputs: Inputs = load_inputs(run_dir / "inputs", cfg)
    now = run_engine(cfg, inputs, reg.floors, reg.iracp)
    recorded = {k: int(v) for k, v in _totals(run_dir).items()}
    if now.regulatory.totals != recorded:
        raise ReproducibilityError("Recomputed totals differ from the run; run `ecl verify` first")
    s = build_samples(now.tape, cfg.client.reporting_date)
    old = run_engine(at_observation(cfg, s.test_date), inputs, reg.floors, reg.iracp)
    y = s.test["target"].to_numpy()
    card = fit_scorecard(s.development)
    gbm = fit_gbm(s.development, s.test, cfg.seed)
    pds = {
        "roll rate (booked method)": _booked_pd(old, s),
        "scorecard": card.predict(s.test),
        "gradient boosting": gbm.pd_test,
    }
    comparison = pl.DataFrame([_metrics(k, p, y) for k, p in pds.items()])
    out = run_dir / "challenger"
    out.mkdir(exist_ok=True)
    _write(out, "comparison.csv", comparison)
    _write(out, "calibration_by_decile.csv", _calibration(pds, y))
    _write(out, "scorecard_bins.csv", card.bins)
    _write(
        out,
        "scorecard_model.csv",
        pl.DataFrame(
            {
                "variable": list(card.params),
                "coefficient": list(card.params.values()),
                "p_value": [card.pvalues[v] for v in card.params],
                "information_value": [card.iv.get(v) for v in card.params],
            }
        ),
    )
    _write(out, "gbm_shap.csv", gbm.shap_summary)
    _write(out, "vintage_curves.csv", vintage_curves(now.tape))
    _write(out, "vintage_cohorts.csv", cohort_curves(now.tape))
    _write(out, "ccf_estimates.csv", estimate_ccf(now.tape))
    summary = {
        "label": LABEL,
        "run_id": manifest.run_id,
        "run_outputs_digest": manifest.outputs_digest,
        "seed": cfg.seed,
        "development_dates": [str(d) for d in s.development_dates],
        "development_rows": s.development.height,
        "development_defaults": int(s.development["target"].sum()),
        "test_date": str(s.test_date),
        "scorecard_psi": _score_psi(card.predict(s.development), pds["scorecard"]),
        "files": {k: v for k, v in hash_tree(out).items() if k != "summary.json"},
    }
    (out / "summary.json").write_bytes(canonical_json(summary) + b"\n")
    log.info("challenger.finished", run_id=manifest.run_id)
    return comparison


def _totals(run_dir: Path) -> dict[str, int]:
    from ecl.report.data import ReportData

    return ReportData.load(run_dir).totals
