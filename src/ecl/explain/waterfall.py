"""Movement waterfall from a prior run to this run (build prompt §9.9, ADR 0014).

Opening ECL (prior run, final) is walked to closing ECL (this run, final) in a fixed
order. Loans are split into written-off, derecognised (repaid/closed), new and
continuing. For continuing loans, model ECL is recomputed at four levels, each changing
one thing from the previous level:

    E0   prior run's model ECL (prior data, stage, parameters, macro)
    L_a  current loan data   | prior stage   | prior parameters | prior macro
    L_b  current loan data   | current stage | prior parameters | prior macro
    L_c  current loan data   | current stage | current params   | prior macro
    L_d  this run's model ECL (everything current)

Steps are differences of integer-paise totals, so they telescope: opening + Σ steps ==
closing holds exactly (asserted). Floor top-ups and overlays are separate steps.
Each loan's contribution to every step is written to ``waterfall_loans.parquet``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import polars as pl
from numpy.typing import NDArray

from ecl.config import load_client_config
from ecl.config.models import ClientConfig
from ecl.dates import month_end_from_index, month_index
from ecl.engine import EngineResult, loan_inputs_frame, model_ecl_paise
from ecl.errors import ReproducibilityError
from ecl.logging import get_logger
from ecl.macro.adjust import ScenarioCurves
from ecl.pd.term_structure import apply_pd_floor, scale_hazards

log = get_logger(__name__)
I64 = NDArray[np.int64]
DERIVED = (
    "lgd_method",
    "lgd_scalar",
    "lgd_source",
    "eir_discount",
    "lgd_discount_rate",
    "lgd_code",
    "prepay_annual",
    "ccf",
    "haircut",
    "recovery_cost_pct",
    "time_to_recovery_months",
    "collateral_decline_annual",
)
TRANSFER_LABELS = {
    (1, 2): "stage transfer 1 to 2",
    (2, 3): "stage transfer 2 to 3",
    (1, 3): "stage transfer 1 to 3",
    (2, 1): "cure 2 to 1",
    (3, 2): "cure 3 to 2",
    (3, 1): "cure 3 to 1",
}


@dataclass(frozen=True)
class PriorRun:
    run_dir: Path
    cfg: ClientConfig
    loans: pl.DataFrame
    lgd: pl.DataFrame
    curves: ScenarioCurves
    totals: dict[str, int]
    multipliers: dict[str, NDArray[np.float64]]


def _curves_from_parquet(
    path: Path, weights: dict[str, float]
) -> tuple[ScenarioCurves, NDArray[np.float64] | None]:
    df = pl.read_parquet(path)
    segs = tuple(sorted(df["segment"].unique().to_list()))
    k1 = int(df["bucket"].max()) + 1  # type: ignore[arg-type]
    h1 = int(df["month"].max()) + 1  # type: ignore[arg-type]

    def arr(name: str) -> NDArray[np.float64]:
        sub = df.filter(pl.col("scenario") == name).sort("segment", "bucket", "month")
        return sub["cumulative_pd"].to_numpy().reshape(len(segs), k1, h1)

    names = tuple(sorted(weights))
    cum = np.stack([arr(n) for n in names])
    ttc = arr("__ttc__") if "__ttc__" in df["scenario"].unique().to_list() else None
    w = np.array([weights[n] for n in names])
    return ScenarioCurves(names, w, segs, cum, ttc=ttc), ttc


def load_prior_run(run_dir: Path) -> PriorRun:
    out = run_dir / "outputs"
    if not (out / "loans.parquet").is_file():
        raise ReproducibilityError(
            f"{run_dir} is not a completed run folder (no outputs/loans.parquet)"
        )
    params = json.loads((out / "parameters.json").read_text(encoding="utf-8"))
    yamls = sorted((run_dir / "config").glob("*.yaml"))
    if len(yamls) != 1:
        raise ReproducibilityError(
            f"Expected one client YAML in {run_dir / 'config'}, found {len(yamls)}"
        )
    curves, _ = _curves_from_parquet(
        out / "model_state" / "pd_curves_full.parquet", params["scenarios"]
    )
    mult_df = pl.read_csv(out / "model_state" / "macro_multipliers.csv")
    mults = (
        {
            s: mult_df.filter(pl.col("scenario") == s).sort("month")["multiplier"].to_numpy()
            for s in mult_df["scenario"].unique().to_list()
        }
        if mult_df.height
        else {}
    )
    return PriorRun(
        run_dir,
        load_client_config(yamls[0]),
        pl.read_parquet(out / "loans.parquet"),
        pl.read_csv(out / "lgd_segments.csv"),
        curves,
        {k: int(v) for k, v in params["totals"].items()},
        mults,
    )


def _align_curves(
    prior: ScenarioCurves, current: ScenarioCurves, notes: list[str]
) -> ScenarioCurves:
    """Prior curves re-indexed to the current segment list and horizon."""
    h1 = current.cum.shape[-1]
    k1 = current.cum.shape[2]
    out = np.zeros((len(prior.names), len(current.segments), k1, h1))
    for g, seg in enumerate(current.segments):
        if seg in prior.segments and prior.cum.shape[2] == k1:
            src = prior.cum[:, prior.segments.index(seg)]
            n = min(h1, src.shape[-1])
            out[:, g, :, :n] = src[..., :n]
            if n < h1:
                out[:, g, :, n:] = src[..., n - 1 : n]
        else:
            notes.append(f"segment '{seg}' has no prior curve; current weighted curve used")
            out[:, g] = current.weighted_cum()[g]
    return replace(prior, segments=current.segments, cum=out)


def _frame_for(
    cfg: ClientConfig, res: EngineResult, lgd: pl.DataFrame, stage: pl.DataFrame
) -> pl.DataFrame:
    base = res.frame.drop([c for c in (*DERIVED, "stage") if c in res.frame.columns])
    base = base.join(stage, on="loan_id", how="left")
    return loan_inputs_frame(cfg, base, lgd)


def _l_c_curves(res: EngineResult, prior: PriorRun, notes: list[str]) -> ScenarioCurves:
    cur = res.curves
    if (
        cur.ttc is None
        or not prior.multipliers
        or set(prior.multipliers) != set(prior.curves.names)
    ):
        notes.append(
            "Parameter and macro changes not separated (no comparable macro multipliers); "
            "both are in 'parameter changes'."
        )
        return cur
    h = cur.ttc.shape[-1] - 1
    cums = []
    for name in prior.curves.names:
        m = np.ones(h)
        src = prior.multipliers[name]
        m[: min(h, src.size)] = src[:h]
        c, _ = apply_pd_floor(scale_hazards(cur.ttc, m), cur.pd_floor)
        cums.append(c)
    return ScenarioCurves(
        prior.curves.names, prior.curves.weights, cur.segments, np.stack(cums), ttc=cur.ttc
    )


def _written_off_since(res: EngineResult, prior_date_idx: int) -> set[str]:
    start = month_end_from_index(prior_date_idx)
    wo = res.tape.filter((pl.col("snapshot_date") > start) & pl.col("write_off_flag"))
    return set(wo["loan_id"].to_list())


def movement_waterfall(
    res: EngineResult, prior: PriorRun
) -> tuple[pl.DataFrame, pl.DataFrame, list[str]]:
    notes: list[str] = []
    rd = res.cfg.client.reporting_date
    prior_rd = prior.cfg.client.reporting_date
    if prior_rd >= rd:
        raise ReproducibilityError(f"Prior run reporting date {prior_rd} is not before {rd}")
    p = prior.loans.select(
        "loan_id",
        pl.col("stage").alias("prior_stage"),
        pl.col("model_ecl_paise").alias("prior_model"),
        pl.col("gross_carrying_amount_paise").alias("prior_gca"),
    )
    c = res.loans.select(
        "loan_id",
        "stage",
        pl.col("model_ecl_paise").alias("current_model"),
        pl.col("gross_carrying_amount_paise").alias("current_gca"),
    )
    wo_ids = _written_off_since(res, month_index(prior_rd))
    j = p.join(c, on="loan_id", how="full", coalesce=True).with_columns(
        pl.col("prior_model", "current_model", "prior_gca", "current_gca").fill_null(0)
    )
    category = (
        pl.when(pl.col("loan_id").is_in(list(wo_ids)) & pl.col("prior_stage").is_not_null())
        .then(pl.lit("write-off"))
        .when(pl.col("stage").is_null())
        .then(pl.lit("derecognised"))
        .when(pl.col("prior_stage").is_null())
        .then(pl.lit("new"))
        .otherwise(pl.lit("continuing"))
    )
    j = j.with_columns(category.alias("category")).sort("loan_id")
    cont_ids = j.filter(pl.col("category") == "continuing").select("loan_id")
    cur_cont = res.frame.join(cont_ids, on="loan_id", how="semi").sort("loan_id")
    sub = replace(res, frame=cur_cont)
    prior_curves = _align_curves(prior.curves, res.curves, notes)
    prior_stage = prior.loans.select("loan_id", "stage")
    cur_stage = res.loans.select("loan_id", "stage")
    fa = _frame_for(prior.cfg, sub, prior.lgd, prior_stage)
    fb = _frame_for(prior.cfg, sub, prior.lgd, cur_stage)
    fc = _frame_for(res.cfg, sub, res.lgd_segments, cur_stage)
    la = model_ecl_paise(prior.cfg, fa, prior_curves)
    lb = model_ecl_paise(prior.cfg, fb, prior_curves)
    lc = model_ecl_paise(res.cfg, fc, _l_c_curves(res, prior, notes))
    levels = pl.DataFrame({"loan_id": cur_cont["loan_id"], "l_a": la, "l_b": lb, "l_c": lc})
    per_loan = j.join(levels, on="loan_id", how="left").with_columns(
        pl.col("l_a", "l_b", "l_c").fill_null(0)
    )
    cont = pl.col("category") == "continuing"
    per_loan = per_loan.with_columns(
        pl.when(pl.col("category") == "write-off")
        .then(pl.col("current_model") - pl.col("prior_model"))
        .otherwise(0)
        .alias("write_offs"),
        pl.when(pl.col("category") == "derecognised")
        .then(-pl.col("prior_model"))
        .otherwise(0)
        .alias("derecognition"),
        pl.when(pl.col("category") == "new")
        .then(pl.col("current_model"))
        .otherwise(0)
        .alias("new_originations"),
        pl.when(cont)
        .then(pl.col("l_a") - pl.col("prior_model"))
        .otherwise(0)
        .alias("exposure_and_ageing"),
        pl.when(cont).then(pl.col("l_b") - pl.col("l_a")).otherwise(0).alias("stage_transfer"),
        pl.when(cont).then(pl.col("l_c") - pl.col("l_b")).otherwise(0).alias("parameter_changes"),
        pl.when(cont)
        .then(pl.col("current_model") - pl.col("l_c"))
        .otherwise(0)
        .alias("macro_scenario_changes"),
    )
    steps = _steps(per_loan, prior.totals, res.regulatory.totals)
    return steps, per_loan, notes


def _steps(per_loan: pl.DataFrame, prior: dict[str, int], cur: dict[str, int]) -> pl.DataFrame:
    rows: list[tuple[str, int, int]] = [
        ("Opening ECL (prior run, final)", prior["final_ecl_paise"], 0)
    ]

    def add(label: str, col: str, mask: pl.Expr | None = None) -> None:
        df = per_loan.filter(mask) if mask is not None else per_loan
        rows.append((label, int(df[col].sum()), int(df.filter(pl.col(col) != 0).height)))

    add("New originations", "new_originations")
    add("Repayments and derecognition", "derecognition")
    for (a, b), label in TRANSFER_LABELS.items():
        add(
            label.capitalize(),
            "stage_transfer",
            (pl.col("category") == "continuing")
            & (pl.col("prior_stage") == a)
            & (pl.col("stage") == b),
        )
    add("Write-offs", "write_offs")
    add("Exposure and ageing of continuing loans", "exposure_and_ageing")
    add("Parameter changes (PD, LGD, EAD assumptions)", "parameter_changes")
    add("Macro and scenario changes", "macro_scenario_changes")
    rows.append(
        (
            "Prudential floor top-ups",
            cur["floor_topup_paise"] - prior.get("floor_topup_paise", 0),
            0,
        )
    )
    rows.append(("Management overlays", cur["overlays_paise"] - prior.get("overlays_paise", 0), 0))
    closing = cur["final_ecl_paise"]
    total = sum(r[1] for r in rows)
    if total != closing:
        raise AssertionError(
            f"Waterfall does not reconcile: opening + steps = {total}, closing = {closing}"
        )
    rows.append(("Closing ECL (this run, final)", closing, 0))
    return pl.DataFrame(rows, schema=["step", "amount_paise", "loans"], orient="row")
