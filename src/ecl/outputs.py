"""Write engine results to ``runs/<run_id>/outputs`` deterministically (ADR 0006).

Money is stored as integer paise; totals are integer sums, so they are exact and do not
depend on summation order. Floats in CSVs use a fixed precision.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from ecl.audit.hashing import canonical_json
from ecl.engine import EngineResult
from ecl.validate.checks import DQException, exceptions_frame
from ecl.validate.model_validation import validate_model

FLOAT_PRECISION = 10


def _csv(df: pl.DataFrame, path: Path) -> None:
    df.write_csv(path, float_precision=FLOAT_PRECISION)


def stage_summary(loans: pl.DataFrame, by: list[str]) -> pl.DataFrame:
    """Loans, gross carrying amount, ECL and coverage by ``by`` columns (paise sums)."""
    return (
        loans.group_by(by)
        .agg(
            pl.len().alias("loans"),
            pl.col("gross_carrying_amount_paise").sum(),
            pl.col("model_ecl_paise").sum(),
            pl.col("floor_topup_paise").sum(),
            pl.col("final_ecl_paise").sum(),
        )
        .with_columns(
            (pl.col("final_ecl_paise") / pl.col("gross_carrying_amount_paise"))
            .fill_nan(0.0)
            .alias("coverage")
        )
        .sort(by)
    )


def transition_frame(res: EngineResult) -> pl.DataFrame:
    rows = []
    labels = res.roll_rates.labels
    for seg, m in sorted(res.roll_rates.segments.items()):
        for i in range(len(labels)):
            for j in range(len(labels)):
                n = int(m.counts[i, j]) if i < len(labels) - 1 else 0
                rows.append(
                    (seg, labels[i], labels[j], n, float(m.matrix[i, j]), i in m.pooled_rows)
                )
    return pl.DataFrame(
        rows,
        schema=["segment", "from_bucket", "to_bucket", "count", "probability", "pooled_row"],
        orient="row",
    )


def curves_frame(res: EngineResult, max_month: int) -> pl.DataFrame:
    c = res.curves
    s, g, k1, h1 = c.cum.shape
    months = min(max_month, h1 - 1)
    si, gi, bi, mi = np.meshgrid(
        np.arange(s), np.arange(g), np.arange(k1), np.arange(1, months + 1), indexing="ij"
    )
    cum = c.cum[si, gi, bi, mi]
    prev = c.cum[si, gi, bi, mi - 1]
    labels = res.roll_rates.labels
    return pl.DataFrame(
        {
            "scenario": [c.names[i] for i in si.ravel()],
            "segment": [c.segments[i] for i in gi.ravel()],
            "bucket": [labels[i] for i in bi.ravel()],
            "month": mi.ravel(),
            "cumulative_pd": cum.ravel(),
            "marginal_pd": (cum - prev).ravel(),
        }
    )


def model_state_curves(res: EngineResult) -> pl.DataFrame:
    """Full-horizon cumulative PD per scenario (and TTC as scenario '__ttc__').

    Saved so a later run's movement waterfall can recompute this quarter's ECL with this
    quarter's parameters.
    """
    c = res.curves
    stacks = [(n, c.cum[i]) for i, n in enumerate(c.names)]
    if c.ttc is not None:
        stacks.append(("__ttc__", c.ttc))
    frames = []
    for name, cum in stacks:
        g, k1, h1 = cum.shape
        gi, bi, mi = np.meshgrid(np.arange(g), np.arange(k1), np.arange(h1), indexing="ij")
        frames.append(
            pl.DataFrame(
                {
                    "scenario": name,
                    "segment": np.array(c.segments)[gi.ravel()],
                    "bucket": bi.ravel().astype(np.int16),
                    "month": mi.ravel().astype(np.int16),
                    "cumulative_pd": cum.ravel(),
                }
            )
        )
    return pl.concat(frames)


def multipliers_frame(res: EngineResult) -> pl.DataFrame:
    m = res.curves.multipliers
    rows = [(s, t + 1, float(v)) for s, arr in sorted(m.items()) for t, v in enumerate(arr)]
    return pl.DataFrame(rows, schema=["scenario", "month", "multiplier"], orient="row")


def parameters(res: EngineResult, extra: dict[str, Any]) -> dict[str, Any]:
    c = res.curves
    fit = c.macro_fit
    return {
        "scenarios": dict(zip(c.names, [float(w) for w in c.weights], strict=True)),
        "pd_floor_rows": c.floored,
        "segments": list(c.segments),
        "segment_merges": [m.__dict__ for m in res.segment_merges],
        "roll_rate_window": [str(res.roll_rates.window_start), str(res.roll_rates.window_end)],
        "lgd": res.lgd_segments.to_dicts(),
        "macro_fit": None
        if fit is None
        else {
            "drivers": list(fit.drivers),
            "lag_quarters": fit.lag_quarters,
            "params": fit.params,
            "pvalues": fit.pvalues,
            "pseudo_r2": fit.pseudo_r2,
            "durbin_watson": fit.durbin_watson,
            "n_quarters": fit.n_quarters,
            "history_mean_dr": fit.history_mean_dr,
            "warnings": fit.warnings,
        },
        **extra,
    }


def write_outputs(
    res: EngineResult, excs: list[DQException], out: Path, extra: dict[str, Any]
) -> None:
    out.mkdir(parents=True, exist_ok=True)
    res.loans.write_parquet(out / "loans.parquet", compression="zstd", statistics=False)
    _csv(stage_summary(res.loans, ["stage"]), out / "summary_by_stage.csv")
    _csv(stage_summary(res.loans, ["segment_rule", "stage"]), out / "summary_by_segment_stage.csv")
    _csv(res.transfers, out / "stage_transfers.csv")
    _csv(transition_frame(res), out / "transition_matrices.csv")
    _csv(curves_frame(res, 120), out / "pd_curves.csv")
    _csv(res.lgd_segments, out / "lgd_segments.csv")
    _csv(res.workout.loan_level, out / "workout_lgd_loans.csv")
    _csv(exceptions_frame(excs), out / "exceptions.csv")
    if res.curves.macro_fit is not None:
        _csv(res.curves.macro_fit.data, out / "macro_fit_data.csv")
    reg = res.regulatory
    _csv(reg.overlays, out / "overlays.csv")
    if reg.floors is not None:
        _csv(reg.floors, out / "regulatory_floors.csv")
    if reg.iracp_by_class is not None:
        _csv(reg.iracp_by_class, out / "iracp_comparison.csv")
    val = validate_model(res)
    vdir = out / "validation"
    vdir.mkdir(exist_ok=True)
    for name in ("calibration_segment", "calibration_bucket", "staging_quality", "psi"):
        df = getattr(val, name)
        if df.height:
            _csv(df, vdir / f"{name}.csv")
    (vdir / "summary.json").write_bytes(canonical_json(val.summary) + b"\n")
    state = out / "model_state"
    state.mkdir(exist_ok=True)
    model_state_curves(res).write_parquet(state / "pd_curves_full.parquet", statistics=False)
    _csv(multipliers_frame(res), state / "macro_multipliers.csv")
    _csv(res.stages.select("loan_id", "stage"), state / "stages.csv")
    (out / "parameters.json").write_bytes(canonical_json(parameters(res, extra)) + b"\n")


def dumps(obj: Any) -> str:
    return json.dumps(obj, indent=2, sort_keys=True, default=str)
