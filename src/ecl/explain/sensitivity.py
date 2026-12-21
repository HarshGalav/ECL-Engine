"""Sensitivity of model ECL (build prompt §9.9).

Each case recomputes model ECL (before floors and overlays) with one input changed:

* PD ±10%: every scenario's monthly hazards × 1.1 / × 0.9 (stages held fixed).
* LGD ±10%: LGD(t) × 1.1 / × 0.9, capped at 1 (stages held fixed).
* 100% weight on each scenario.
* Stage 2 DPD threshold shifts: loans re-staged with the alternative threshold.

Results are integer paise; ``change_paise`` is against the base model ECL.
"""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import polars as pl

from ecl.engine import EngineResult, model_ecl_paise
from ecl.pd.term_structure import scale_hazards
from ecl.staging.stage import LifetimePdLookup, stage_as_of

PD_SHOCKS = (1.1, 0.9)
LGD_SHOCKS = (1.1, 0.9)


def _pd_shock(res: EngineResult, k: float) -> int:
    c = res.curves
    cum = np.stack(
        [scale_hazards(c.cum[i], np.full(c.cum.shape[-1] - 1, k)) for i in range(len(c.names))]
    )
    return int(model_ecl_paise(res.cfg, res.frame, replace(c, cum=cum)).sum())


def _single_scenario(res: EngineResult, i: int) -> int:
    c = res.curves
    w = np.zeros(len(c.names))
    w[i] = 1.0
    return int(model_ecl_paise(res.cfg, res.frame, replace(c, weights=w)).sum())


def _stage2_threshold(res: EngineResult, threshold: int) -> int:
    cfg = res.cfg.model_copy(
        update={"staging": res.cfg.staging.model_copy(update={"stage2_dpd_threshold": threshold})}
    )
    lookup = LifetimePdLookup(res.curves.segments, res.curves.weighted_cum())
    stages = stage_as_of(res.tape, cfg.client.reporting_date, cfg, lookup)
    frame = res.frame.drop("stage").join(
        stages.select("loan_id", "stage"), on="loan_id", how="left"
    )
    return int(model_ecl_paise(cfg, frame, res.curves).sum())


def sensitivity_table(res: EngineResult, stage2_thresholds: list[int]) -> pl.DataFrame:
    base = int(res.loans["model_ecl_paise"].sum())
    rows: list[tuple[str, str, int]] = [
        ("base", "Model ECL as reported (before floors and overlays)", base)
    ]
    for k in PD_SHOCKS:
        rows.append((f"pd_x{k:g}", f"All PDs (monthly hazards) x {k:g}", _pd_shock(res, k)))
    for k in LGD_SHOCKS:
        v = int(model_ecl_paise(res.cfg, res.frame, res.curves, lgd_mult=k).sum())
        rows.append((f"lgd_x{k:g}", f"All LGDs x {k:g} (capped at 100%)", v))
    for i, name in enumerate(res.curves.names):
        rows.append(
            (f"scenario_{name}_100pct", f"100% weight on '{name}'", _single_scenario(res, i))
        )
    current = res.cfg.staging.stage2_dpd_threshold
    for t in stage2_thresholds:
        if t != current:
            rows.append(
                (
                    f"stage2_dpd_gt_{t}",
                    f"Stage 2 DPD threshold {t} instead of {current}",
                    _stage2_threshold(res, t),
                )
            )
    df = pl.DataFrame(rows, schema=["case", "description", "model_ecl_paise"], orient="row")
    return df.with_columns(
        (pl.col("model_ecl_paise") - base).alias("change_paise"),
        ((pl.col("model_ecl_paise") - base) / base if base else pl.lit(0.0)).alias("change_pct"),
    )
